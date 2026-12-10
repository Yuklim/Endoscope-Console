"""DICOM 通信日志：逐步记录关联建立/拒绝、上下文协商、DIMSE 请求与响应、状态码和耗时。

用途是联调和故障排查。例如 C-STORE 失败时，按 SOP Instance UID 找到那次通信，就能看出是
"连不上"、"关联被拒（如 Called AE 不对）"、"SOP Class / 传输语法没被接受"，还是"对端返回存储失败"。

- 发送端（本软件，SCU）：每次 C-ECHO / C-STORE 是一次"操作"，用 :meth:`DicomCommLog.start_operation`
  开始，把 :meth:`CommOperation.handlers` 交给 ``AE.associate(evt_handlers=...)``，结束时调用
  :meth:`CommOperation.finish` 写一行汇总。
- 接收端（tools/mock_pacs_scp.py，SCP）：把 :meth:`DicomCommLog.scp_handlers` 交给
  ``AE.start_server(evt_handlers=...)``，每个进来的关联自动编号。

日志按天写成文本文件 ``dicom_comm_YYYYMMDD.log``，每行格式::

    2026-12-10 15:07:21.102 INFO  [dicom] [scu-1a2b3c4d] Association accepted: ENDO_SCU -> MOCK_PACS (127.0.0.1:11112)

方括号里是操作编号，同一次通信的所有行编号相同，导出时可按图像 UID 把整次通信一起取出。
日志只记 UID、AE Title、IP/端口和状态，不记患者姓名等资料（PRD FR-14 日志最小化）。
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Iterable

LOG_FILE_PREFIX = "dicom_comm_"
LOG_FILE_SUFFIX = ".log"

_LINE_RE = re.compile(
    r"^(?P<day>\d{4}-\d{2}-\d{2}) (?P<time>\d{2}:\d{2}:\d{2}\.\d{3}) (?P<level>[A-Z]+)\s+"
    r"\[dicom\] \[(?P<op>[^\]]+)\] (?P<msg>.*)$"
)

# A-ABORT 来源与 A-P-ABORT 原因（PS3.8 9.3.8）
_ABORT_SOURCES = {0: "service-user", 1: "reserved", 2: "service-provider"}
_PROVIDER_REASONS = {
    0: "reason-not-specified",
    1: "unrecognized-PDU",
    2: "unexpected-PDU",
    4: "unrecognized-PDU-parameter",
    5: "unexpected-PDU-parameter",
    6: "invalid-PDU-parameter-value",
}

# DIMSE 命令名，如 C_STORE_RQ -> C-STORE-RQ
_DIMSE_NAME_RE = re.compile(r"^([A-Z])_([A-Z]+)_(RQ|RSP)$")


def uid_label(uid) -> str:
    """UID 的标准名称（如 VL Endoscopic Image Storage），没有名称时返回 UID 本身。"""
    text = str(uid or "")
    try:
        from pydicom.uid import UID

        name = UID(text).name
    except Exception:  # pragma: no cover - pydicom 总是可用
        name = ""
    return name if name and name != text else text


def status_label(code: int | None) -> str:
    """状态码加说明，如 ``0x0000 (Success)``、``0x0110 (Processing Failure)``。"""
    if code is None:
        return "none (no response)"
    try:
        from pynetdicom.status import (
            GENERAL_STATUS,
            STORAGE_SERVICE_CLASS_STATUS,
            VERIFICATION_SERVICE_CLASS_STATUS,
            code_to_category,
        )

        entry = (
            STORAGE_SERVICE_CLASS_STATUS.get(code)
            or VERIFICATION_SERVICE_CLASS_STATUS.get(code)
            or GENERAL_STATUS.get(code)
        )
        text = (entry[1] or entry[0]) if entry else code_to_category(code)
    except Exception:  # pragma: no cover
        text = "Unknown"
    return f"0x{code:04X} ({text})"


def _dimse_name(message) -> str:
    raw = type(message).__name__
    match = _DIMSE_NAME_RE.match(raw)
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}" if match else raw


def _ae_text(value: object) -> str:
    if isinstance(value, bytes):
        value = value.decode("ascii", "replace")
    return str(value).strip() or "-"


def _one_line(text: object) -> str:
    return " ".join(str(text).split())


class DicomCommLog:
    """按天落盘的 DICOM 通信日志（线程安全：关联线程与界面线程都会写）。"""

    def __init__(self, log_dir: str | Path, *, echo: Callable[[str], None] | None = None) -> None:
        self._dir = Path(log_dir)
        self._lock = threading.Lock()
        self._echo = echo  # 额外输出（如模拟 PACS 打到控制台）

    @property
    def log_dir(self) -> Path:
        return self._dir

    def path_for(self, day: date) -> Path:
        return self._dir / f"{LOG_FILE_PREFIX}{day:%Y%m%d}{LOG_FILE_SUFFIX}"

    # ---------- 写 ----------

    def write(self, op_id: str, level: str, message: str, when: datetime | None = None) -> None:
        when = when or datetime.now()
        line = (
            f"{when:%Y-%m-%d %H:%M:%S}.{when.microsecond // 1000:03d} "
            f"{level:<5} [dicom] [{op_id}] {_one_line(message)}"
        )
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            with self.path_for(when.date()).open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        if self._echo is not None:
            self._echo(line)

    def start_operation(
        self,
        operation: str,
        *,
        calling_ae: str,
        called_ae: str,
        host: str,
        port: int,
        sop_instance_uid: str = "",
        sop_class_uid: str = "",
    ) -> "CommOperation":
        return CommOperation(
            self,
            operation,
            calling_ae=calling_ae,
            called_ae=called_ae,
            host=host,
            port=port,
            sop_instance_uid=sop_instance_uid,
            sop_class_uid=sop_class_uid,
        )

    def scp_handlers(self) -> list:
        """接收端（SCP）用的事件处理器：每个进来的关联单独编号、单独计时。"""
        trackers: dict[int, _AssociationTracker] = {}
        guard = threading.Lock()

        def tracker_for(event) -> _AssociationTracker:
            key = id(event.assoc)
            with guard:
                tracker = trackers.get(key)
                if tracker is None:
                    tracker = _AssociationTracker(self, f"scp-{uuid.uuid4().hex[:8]}", role="SCP")
                    trackers[key] = tracker
                return tracker

        def forget(event) -> None:
            with guard:
                trackers.pop(id(event.assoc), None)

        return _bind_handlers(tracker_for, on_close=forget)

    # ---------- 读 / 导出 ----------

    def available_days(self) -> list[date]:
        days: list[date] = []
        if not self._dir.is_dir():
            return days
        for path in self._dir.glob(f"{LOG_FILE_PREFIX}*{LOG_FILE_SUFFIX}"):
            stamp = path.name[len(LOG_FILE_PREFIX) : -len(LOG_FILE_SUFFIX)]
            try:
                days.append(datetime.strptime(stamp, "%Y%m%d").date())
            except ValueError:
                continue
        return sorted(days)

    def read(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        sop_instance_uid: str | None = None,
    ) -> list[str]:
        """按日期范围读日志；给了图像 UID 时，返回涉及该图像的每次通信的全部行。"""
        lines: list[str] = []
        for day in self.available_days():
            if date_from and day < date_from:
                continue
            if date_to and day > date_to:
                continue
            with self.path_for(day).open(encoding="utf-8") as f:
                lines.extend(line.rstrip("\n") for line in f if line.strip())
        if not sop_instance_uid:
            return lines
        wanted_ops = {
            match.group("op")
            for line in lines
            if sop_instance_uid in line and (match := _LINE_RE.match(line))
        }
        return [
            line
            for line in lines
            if (match := _LINE_RE.match(line)) and match.group("op") in wanted_ops
        ]

    def export(
        self,
        output_path: str | Path,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        sop_instance_uid: str | None = None,
        source: str = "Endoscope Console (SCU)",
    ) -> int:
        """导出为文本文件（开头几行以 # 标注导出条件），返回导出的日志行数。"""
        lines = self.read(date_from=date_from, date_to=date_to, sop_instance_uid=sop_instance_uid)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        header = [
            "# DICOM 通信日志导出",
            f"# 来源：{source}",
            f"# 导出时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
            f"# 日期范围：{date_from or '最早'} ~ {date_to or '最新'}",
            f"# 图像 SOP Instance UID：{sop_instance_uid or '全部'}",
            f"# 行数：{len(lines)}",
            "# 格式：日期 时间 级别 [dicom] [操作编号] 内容；同一次通信的各行操作编号相同",
            "",
        ]
        out.write_text("\n".join(header + lines) + "\n", encoding="utf-8")
        return len(lines)


class CommOperation:
    """发送端（SCU）的一次 C-ECHO / C-STORE 操作。"""

    def __init__(
        self,
        log: DicomCommLog,
        operation: str,
        *,
        calling_ae: str,
        called_ae: str,
        host: str,
        port: int,
        sop_instance_uid: str,
        sop_class_uid: str,
    ) -> None:
        self.op_id = f"scu-{uuid.uuid4().hex[:8]}"
        self._log = log
        self._operation = operation
        self._started = time.monotonic()
        self._tracker = _AssociationTracker(log, self.op_id, role="SCU", host=host, port=port)
        target = f"{called_ae} ({host}:{port})"
        detail = f"{operation} start: {calling_ae} -> {target}"
        if sop_instance_uid:
            detail += f", SOP Instance UID={sop_instance_uid}"
        if sop_class_uid:
            detail += f", SOP Class={uid_label(sop_class_uid)}"
        log.write(self.op_id, "INFO", detail)

    def log(self, level: str, message: str) -> None:
        self._log.write(self.op_id, level, message)

    def log_proposed_contexts(self, contexts: Iterable) -> None:
        for ctx in contexts:
            syntaxes = ", ".join(uid_label(ts) for ts in ctx.transfer_syntax)
            self.log("DEBUG", f"Proposed context: {uid_label(ctx.abstract_syntax)} | {syntaxes}")

    def handlers(self) -> list:
        return _bind_handlers(lambda _event: self._tracker)

    def finish(self, *, result: str, status: str = "", stage: str = "", detail: str = "") -> None:
        elapsed = (time.monotonic() - self._started) * 1000
        ok = result in ("SUCCESS", "WARNING")
        text = (
            f"{self._operation} finished: result={result}, status={status or 'none'}, "
            f"stage={stage or '-'}, elapsed={elapsed:.0f} ms"
        )
        if detail:
            text += f" | {detail}"
        self.log("INFO" if ok else "ERROR", text)


class _AssociationTracker:
    """把一个关联里发生的 pynetdicom 事件翻译成日志行，并记录请求耗时。"""

    def __init__(
        self,
        log: DicomCommLog,
        op_id: str,
        *,
        role: str,
        host: str = "",
        port: int = 0,
    ) -> None:
        self._log = log
        self.op_id = op_id
        self._role = role
        self._host = host
        self._port = port
        self._connected = False
        self._opened_at: float | None = None
        self._pending: dict[int, float] = {}  # MessageID -> 请求时刻（发送端：发出；接收端：收到）
        self._contexts: dict[int, str] = {}  # 上下文 ID -> 传输语法

    def _write(self, event, level: str, message: str) -> None:
        self._log.write(self.op_id, level, message, getattr(event, "timestamp", None))

    def _peer(self, event) -> str:
        assoc = event.assoc
        req, acc = assoc.requestor, assoc.acceptor
        if self._role == "SCU":
            return f"{req.ae_title} -> {acc.ae_title} ({self._host or acc.address}:{self._port or acc.port})"
        return f"{req.ae_title} ({req.address}:{req.port}) -> {acc.ae_title}"

    # ---- 连接 ----
    def on_conn_open(self, event) -> None:
        self._connected = True
        self._opened_at = time.monotonic()
        address = getattr(event, "address", ("", ""))
        if self._role == "SCU":
            self._write(event, "DEBUG", f"TCP connection established: {address[0]}:{address[1]}")
        else:
            self._write(event, "INFO", f"Incoming TCP connection from {address[0]}:{address[1]}")

    def on_conn_close(self, event) -> None:
        if not self._connected and self._role == "SCU":
            self._write(
                event,
                "ERROR",
                f"TCP connection failed: {self._host}:{self._port} unreachable "
                "(peer not running, wrong host/port, or blocked by firewall)",
            )
            return
        lasted = f" after {(time.monotonic() - self._opened_at) * 1000:.0f} ms" if self._opened_at else ""
        self._write(event, "DEBUG", f"Connection closed{lasted}")

    # ---- 关联控制（A-ASSOCIATE / A-RELEASE / A-ABORT） ----
    def on_acse(self, event, sent: bool) -> None:
        primitive = getattr(event, "primitive", None)
        kind = type(primitive).__name__
        direction = "Sent" if sent else "Received"
        if kind == "A_ASSOCIATE":
            result = getattr(primitive, "result", None)
            if result is None:
                if self._role == "SCU" and sent:
                    self._write(event, "INFO", f"Requesting association: {self._peer(event)}")
                elif self._role == "SCP" and not sent:
                    # 从 A-ASSOCIATE-RQ 报文取双方 AE：此时关联对象上的 AE 还没填好
                    calling = _ae_text(getattr(primitive, "calling_ae_title", ""))
                    called = _ae_text(getattr(primitive, "called_ae_title", ""))
                    req = event.assoc.requestor
                    self._write(
                        event,
                        "INFO",
                        f"Association requested: {calling} ({req.address}:{req.port}) -> called AE {called}",
                    )
                return
            if result != 0:
                self._write(
                    event,
                    "WARN",
                    f"Association rejected ({'by us' if sent else 'by peer'}): {self._peer(event)} | "
                    f"result={getattr(primitive, 'result_str', result)}, "
                    f"source={getattr(primitive, 'source_str', '-')}, "
                    f"reason={getattr(primitive, 'reason_str', '-')}",
                )
        elif kind in ("A_ABORT", "A_P_ABORT"):
            source = getattr(primitive, "abort_source", None)
            reason = getattr(primitive, "provider_reason", None)
            extra = ""
            if source is not None:
                extra += f" source={_ABORT_SOURCES.get(source, source)}"
            if reason is not None:
                extra += f" reason={_PROVIDER_REASONS.get(reason, reason)}"
            self._write(event, "WARN", f"{direction} {kind.replace('_', '-')}{extra}")

    def on_requested(self, event) -> None:
        # 请求内容在 on_acse 里从 A-ASSOCIATE-RQ 报文记录（这里 AE Title 还没解析出来）
        return

    def on_accepted(self, event) -> None:
        assoc = event.assoc
        self._write(event, "INFO", f"Association accepted: {self._peer(event)}")
        for ctx in assoc.accepted_contexts:
            ts = ctx.transfer_syntax[0] if ctx.transfer_syntax else ""
            self._contexts[ctx.context_id] = str(ts)
            self._write(
                event,
                "DEBUG",
                f"Context #{ctx.context_id} accepted: {uid_label(ctx.abstract_syntax)} / {uid_label(ts)}",
            )
        for ctx in assoc.rejected_contexts:
            reason = getattr(ctx, "status", None) or f"result={ctx.result}"
            self._write(
                event,
                "WARN",
                f"Context #{ctx.context_id} rejected: {uid_label(ctx.abstract_syntax)} ({reason})",
            )
        if not assoc.accepted_contexts:
            self._write(event, "WARN", "No presentation context accepted: nothing can be sent on this association")

    def on_released(self, event) -> None:
        self._write(event, "INFO", f"Association released: {self._peer(event)}")

    def on_aborted(self, event) -> None:
        self._write(event, "WARN", "Association aborted")

    # ---- DIMSE 消息 ----
    def on_dimse(self, event, sent: bool) -> None:
        message = event.message
        command = message.command_set
        name = _dimse_name(message)
        direction = "Sent" if sent else "Received"
        if name.endswith("-RQ"):
            msg_id = getattr(command, "MessageID", None)
            if msg_id is not None:
                self._pending[int(msg_id)] = time.monotonic()
            parts = [f"MsgID={msg_id}"]
            sop_class = getattr(command, "AffectedSOPClassUID", None)
            if sop_class:
                parts.append(f"SOP Class={uid_label(sop_class)}")
            instance = getattr(command, "AffectedSOPInstanceUID", None)
            if instance:
                parts.append(f"SOP Instance UID={instance}")
            self._write(event, "INFO", f"{direction} {name}: {', '.join(parts)}")
            ctx_id = getattr(message, "context_id", None)
            ts = self._contexts.get(ctx_id) if ctx_id is not None else None
            if ts:
                self._write(event, "DEBUG", f"Transfer Syntax: {uid_label(ts)} (context #{ctx_id})")
            return
        status = getattr(command, "Status", None)
        status_code = int(status) if status is not None else None
        responded = getattr(command, "MessageIDBeingRespondedTo", None)
        started = self._pending.pop(int(responded), None) if responded is not None else None
        timing = f", {(time.monotonic() - started) * 1000:.0f} ms" if started is not None else ""
        level = "INFO" if status_code is not None and (status_code == 0 or 0xB000 <= status_code <= 0xBFFF) else "WARN"
        self._write(event, level, f"{direction} {name}: status={status_label(status_code)}{timing}")


def _bind_handlers(tracker_for: Callable, on_close: Callable | None = None) -> list:
    from pynetdicom import evt

    def close(event) -> None:
        tracker_for(event).on_conn_close(event)
        if on_close is not None:
            on_close(event)

    return [
        (evt.EVT_CONN_OPEN, lambda e: tracker_for(e).on_conn_open(e)),
        (evt.EVT_CONN_CLOSE, close),
        (evt.EVT_REQUESTED, lambda e: tracker_for(e).on_requested(e)),
        (evt.EVT_ACSE_SENT, lambda e: tracker_for(e).on_acse(e, sent=True)),
        (evt.EVT_ACSE_RECV, lambda e: tracker_for(e).on_acse(e, sent=False)),
        (evt.EVT_ACCEPTED, lambda e: tracker_for(e).on_accepted(e)),
        (evt.EVT_RELEASED, lambda e: tracker_for(e).on_released(e)),
        (evt.EVT_ABORTED, lambda e: tracker_for(e).on_aborted(e)),
        (evt.EVT_DIMSE_SENT, lambda e: tracker_for(e).on_dimse(e, sent=True)),
        (evt.EVT_DIMSE_RECV, lambda e: tracker_for(e).on_dimse(e, sent=False)),
    ]


def parse_day(text: str) -> date | None:
    """把 ``YYYY-MM-DD`` / ``YYYYMMDD`` 解析成日期；空字符串返回 None，格式不对抛 ValueError。"""
    text = (text or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"日期格式应为 YYYY-MM-DD：{text}")


__all__ = [
    "CommOperation",
    "DicomCommLog",
    "parse_day",
    "status_label",
    "uid_label",
]
