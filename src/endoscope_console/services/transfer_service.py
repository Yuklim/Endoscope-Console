"""任务三（DICOM 图像传输）应用服务：接收端配置、C-ECHO、单张/批量 C-STORE、重试与 Secondary Capture 降级。

状态规则（PRD FR-12 / FR-13 / FR-14，docs/接口与数据契约.md）：
- 只有对端返回 0x0000 或 0xB000 段警告时才置 sent=1；
- 失败保持 sent=0、保留本地文件；状态无法确认时记为 UNKNOWN，不显示成功；
- 每次真正发起网络请求都新增一条 transfer_attempts，永不覆盖历史；
- 发送前本地文件不可用时直接拦截，不发起网络请求。
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from endoscope_console.capture.device_adapter import CapturedFrame
from endoscope_console.config import TRANSFER_TIMEOUT_SECONDS
from endoscope_console.dicom.contract import SECONDARY_CAPTURE_IMAGE_STORAGE
from endoscope_console.dicom.encoder import DicomEncoder
from endoscope_console.models.domain import ImageInstance, TransferAttempt, TransferConfig
from endoscope_console.models.enums import ImageStatus, SopClassProfile, TransferResult
from endoscope_console.storage.local_storage import LocalStorage
from endoscope_console.storage.repositories import (
    AuditRepository,
    ExamRepository,
    ImageIndexRow,
    ImageRepository,
    TransferAttemptRepository,
    TransferConfigRepository,
)
from endoscope_console.transfer.comm_log import DicomCommLog
from endoscope_console.transfer.scu import DicomScu, EchoOutcome, TransferOutcome

NOT_CONFIGURED_MESSAGE = "尚未配置接收端（主机、端口、AE Title），禁止发送，请先在上方保存接收端配置"
FILE_UNAVAILABLE_MESSAGE = "本地文件不可用（缺失或不可读），已停止发送，未发起网络请求"


@dataclass(frozen=True)
class SendResult:
    """单张图像一次发送的结果。result 为 None 表示发送前就被拦截，没有发起网络请求。"""

    sop_instance_uid: str
    result: TransferResult | None
    message: str
    dicom_status: str = ""
    failure_stage: str = ""
    attempt_id: int | None = None
    can_fallback_secondary_capture: bool = False
    fallback_sop_instance_uid: str = ""
    retry_pending: bool = False

    @property
    def accepted(self) -> bool:
        return self.result in (TransferResult.SUCCESS, TransferResult.WARNING)

    @property
    def blocked(self) -> bool:
        return self.result is None


@dataclass(frozen=True)
class BatchSummary:
    """批量发送汇总（PRD FR-16）。"""

    results: list[SendResult] = field(default_factory=list)
    cancelled: bool = False

    @property
    def success_count(self) -> int:
        return sum(1 for r in self.results if r.accepted)

    @property
    def failed_count(self) -> int:
        return sum(1 for r in self.results if r.result == TransferResult.FAILED)

    @property
    def unknown_count(self) -> int:
        return sum(1 for r in self.results if r.result == TransferResult.UNKNOWN)

    @property
    def blocked_count(self) -> int:
        return sum(1 for r in self.results if r.blocked)

    @property
    def fallback_candidates(self) -> list[str]:
        return [r.sop_instance_uid for r in self.results if r.can_fallback_secondary_capture]

    def summary_text(self) -> str:
        text = f"{self.success_count} 成功 {self.failed_count} 失败"
        if self.unknown_count:
            text += f" {self.unknown_count} 待确认"
        if self.blocked_count:
            text += f" {self.blocked_count} 未发送（已拦截）"
        if self.cancelled:
            text += "（已手动停止，剩余图像未发送）"
        return text


class TransferService:
    """DICOM 传输编排服务（成员 C）。所有方法都可在后台线程调用：每次数据库操作各自开连接。"""

    def __init__(
        self,
        *,
        scu: DicomScu,
        images: ImageRepository,
        attempts: TransferAttemptRepository,
        configs: TransferConfigRepository,
        exams: ExamRepository,
        audits: AuditRepository,
        encoder: DicomEncoder,
        fallback_storage: LocalStorage,
        timeout: float = TRANSFER_TIMEOUT_SECONDS,
        comm_log: DicomCommLog | None = None,
    ) -> None:
        self._scu = scu
        # DICOM 通信日志：SCU 负责写，这里负责查看与导出
        self._comm_log = comm_log
        self._images = images
        self._attempts = attempts
        self._configs = configs
        self._exams = exams
        self._audits = audits
        self._encoder = encoder
        # 降级生成的 Secondary Capture 文件放在 DICOM 主目录之外，避免被一致性体检当成孤儿文件
        self._fallback_storage = fallback_storage
        self._timeout = timeout

    # ---------- 接收端配置（FR-11）与连通测试（FR-15） ----------

    def get_config(self) -> TransferConfig | None:
        return self._configs.get_active()

    def save_config(
        self,
        *,
        host: str,
        port: str | int,
        calling_ae_title: str,
        called_ae_title: str,
    ) -> TransferConfig:
        """校验并保存接收端配置；不合法时抛 ValueError 并指出字段，原配置保持不变。"""
        port_text = str(port).strip()
        if not port_text:
            raise ValueError("端口不能为空")
        if not port_text.isdigit():
            raise ValueError(f"端口必须是 1~65535 的整数，当前值：{port_text}")
        config = TransferConfig(
            host=host,
            port=int(port_text),
            calling_ae_title=calling_ae_title,
            called_ae_title=called_ae_title,
        )
        try:
            saved = self._configs.save_active(config)
        except ValueError as exc:
            self._audits.record(
                action="TRANSFER_CONFIG",
                target_type="TransferConfig",
                target_id="-",
                result="FAIL",
                summary=str(exc),
            )
            raise
        self._audits.record(
            action="TRANSFER_CONFIG",
            target_type="TransferConfig",
            target_id=str(saved.config_id),
            result="SUCCESS",
            summary=f"保存接收端配置：{saved.target_summary}，Calling AE={saved.calling_ae_title}",
        )
        return saved

    def schedule(self) -> tuple[int, int] | None:
        return self._configs.schedule()

    def set_schedule(self, config_id: int, seconds: int) -> None:
        if seconds != 0 and not 5 <= seconds <= 3600:
            raise ValueError("定时间隔应为 5 至 3600 秒")
        self._configs.set_schedule(config_id, seconds)
        self._audits.record(
            action="AUTO_TRANSFER", target_type="TransferConfig",
            target_id=str(config_id), result="SUCCESS",
            summary=f"每 {seconds} 秒发送新影像" if seconds else "关闭定时发送",
        )

    def send_scheduled(self, config_id: int, progress, should_stop) -> BatchSummary:
        uids = self._configs.scheduled_uids(config_id)
        results = []
        for index, uid in enumerate(uids, 1):
            if should_stop():
                return BatchSummary(results, cancelled=True)
            image, config, blocked = self._precheck(uid, allow_resend=False)
            if blocked:
                result = blocked
            else:
                assert image is not None and config is not None
                if config.config_id != config_id:
                    break
                result = self._do_send(
                    image, config, file_path=image.file_path, sop_class_uid=image.sop_class_uid,
                    transfer_syntax_uid=image.transfer_syntax_uid, scheduled=True,
                )
            results.append(result)
            progress(index, len(uids), result)
            if result.retry_pending:
                # 同一接收端不可达，剩余队列下轮继续，避免每张都等待超时。
                break
        return BatchSummary(results)

    def test_connection(self) -> EchoOutcome:
        config = self.get_config()
        if config is None:
            return EchoOutcome(success=False, dicom_status="", message=NOT_CONFIGURED_MESSAGE)
        try:
            outcome = self._scu.c_echo(config, timeout=self._timeout)
        except Exception as exc:
            outcome = EchoOutcome(success=False, dicom_status="", message=f"C-ECHO 异常：{exc}")
        self._audits.record(
            action="TRANSFER_ECHO",
            target_type="TransferConfig",
            target_id=str(config.config_id),
            result="SUCCESS" if outcome.success else "FAIL",
            summary=f"{config.target_summary}：{outcome.dicom_status or '无状态'}",
        )
        return outcome

    # ---------- DICOM 通信日志（联调与故障排查） ----------

    @property
    def has_comm_log(self) -> bool:
        return self._comm_log is not None

    def read_comm_log(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        sop_instance_uid: str | None = None,
    ) -> list[str]:
        if self._comm_log is None:
            return []
        return self._comm_log.read(date_from=date_from, date_to=date_to, sop_instance_uid=sop_instance_uid)

    def export_comm_log(
        self,
        output_path: str | Path,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        sop_instance_uid: str | None = None,
    ) -> int:
        """导出通信日志文本，返回行数；导出动作记入审计日志（只记文件名与条件，不记内容）。"""
        if self._comm_log is None:
            raise RuntimeError("未启用 DICOM 通信日志")
        try:
            count = self._comm_log.export(
                output_path, date_from=date_from, date_to=date_to, sop_instance_uid=sop_instance_uid
            )
        except OSError as exc:
            self._audits.record(
                action="COMM_LOG_EXPORT",
                target_type="File",
                target_id=Path(output_path).name,
                result="FAIL",
                summary=f"导出通信日志失败：{exc}",
            )
            raise
        self._audits.record(
            action="COMM_LOG_EXPORT",
            target_type="File",
            target_id=Path(output_path).name,
            result="SUCCESS",
            summary=(
                f"导出 DICOM 通信日志 {count} 行（日期 {date_from or '最早'}~{date_to or '最新'}，"
                f"图像 {sop_instance_uid or '全部'}）"
            ),
        )
        return count

    # ---------- 查询 ----------

    def list_images(
        self, *, exam_id: str = "", only_unsent: bool = False
    ) -> list[ImageIndexRow]:
        return self._images.search_index(
            exam_id=exam_id, sent=False if only_unsent else None
        )

    def list_attempts(self, sop_instance_uid: str) -> list[TransferAttempt]:
        return self._attempts.list_by_image(sop_instance_uid)

    # ---------- 发送（FR-12 / FR-13） ----------

    def _precheck(
        self, sop_instance_uid: str, *, allow_resend: bool
    ) -> tuple[ImageInstance | None, TransferConfig | None, SendResult | None]:
        """发送前检查；返回拦截结果时不得发起网络请求。"""

        def blocked(message: str, stage: str) -> SendResult:
            return SendResult(sop_instance_uid, None, message, failure_stage=stage)

        config = self.get_config()
        if config is None:
            return None, None, blocked(NOT_CONFIGURED_MESSAGE, "config")
        image = self._images.get(sop_instance_uid)
        if image is None:
            return None, None, blocked("图像记录不存在", "file_check")
        if image.status == ImageStatus.SENDING:
            return None, None, blocked("该图像正在发送中，请等待本次结果", "busy")
        if image.sent and not allow_resend:
            return None, None, blocked("该图像已协议层发送成功，未重复发送", "already_sent")
        if not LocalStorage.verify_readable(image.file_path):
            if image.status != ImageStatus.FILE_MISSING:
                self._images.update_status(sop_instance_uid, ImageStatus.FILE_MISSING)
            self._audits.record(
                action="TRANSFER_SEND",
                target_type="Image",
                target_id=sop_instance_uid,
                result="FAIL",
                summary=FILE_UNAVAILABLE_MESSAGE,
            )
            return None, None, blocked(FILE_UNAVAILABLE_MESSAGE, "file_check")
        return image, config, None

    def send_image(self, sop_instance_uid: str, *, allow_resend: bool = False) -> SendResult:
        image, config, blocked = self._precheck(sop_instance_uid, allow_resend=allow_resend)
        if blocked is not None:
            return blocked
        assert image is not None and config is not None
        return self._do_send(
            image,
            config,
            file_path=image.file_path,
            sop_class_uid=image.sop_class_uid,
            transfer_syntax_uid=image.transfer_syntax_uid,
        )

    def send_batch(
        self,
        sop_instance_uids: list[str],
        *,
        progress: Callable[[int, int, SendResult], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> BatchSummary:
        """依次发送；单张失败不影响后续，已成功的图像跳过（FR-16）。"""
        results: list[SendResult] = []
        total = len(sop_instance_uids)
        for index, uid in enumerate(sop_instance_uids, start=1):
            if should_stop is not None and should_stop():
                return BatchSummary(results=results, cancelled=True)
            result = self.send_image(uid)
            results.append(result)
            if progress is not None:
                progress(index, total, result)
        return BatchSummary(results=results)

    def send_as_secondary_capture(self, sop_instance_uid: str) -> SendResult:
        """对端不接受 VL Endoscopic 时，经技师确认后用保留的原图重编码为 Secondary Capture 发送。

        原 .dcm 文件和数据库记录不改动；新对象使用新的 SOP Instance UID（不同 SOP Class 的对象
        不能共用实例 UID），降级动作和新 UID 写入发送历史。成功后原图像记录置 sent=1。
        """
        image, config, blocked = self._precheck(sop_instance_uid, allow_resend=False)
        if blocked is not None:
            return blocked
        assert image is not None and config is not None
        if image.sop_class_uid == SECONDARY_CAPTURE_IMAGE_STORAGE:
            return SendResult(
                sop_instance_uid, None, "该图像本身就是 Secondary Capture，无需降级", failure_stage="fallback"
            )
        endo_exam = self._exams.get_endoscopic_exam(image.exam_id)
        if endo_exam is None:
            return SendResult(sop_instance_uid, None, "找不到图像所属检查，无法降级重编码", failure_stage="fallback")
        try:
            frame = self._load_source_frame(image)
            encoded = self._encoder.encode_and_save(
                endo_exam,
                frame,
                storage=self._fallback_storage,
                instance_number=image.instance_number,
                profile=SopClassProfile.SECONDARY_CAPTURE,
            )
        except Exception as exc:
            self._audits.record(
                action="TRANSFER_FALLBACK_SC",
                target_type="Image",
                target_id=sop_instance_uid,
                result="FAIL",
                summary=f"Secondary Capture 重编码失败：{exc}",
            )
            return SendResult(
                sop_instance_uid, None, f"Secondary Capture 重编码失败：{exc}", failure_stage="fallback"
            )
        self._audits.record(
            action="TRANSFER_FALLBACK_SC",
            target_type="Image",
            target_id=sop_instance_uid,
            result="SUCCESS",
            summary=f"技师确认降级为 Secondary Capture，新 SOP Instance UID={encoded.sop_instance_uid}",
        )
        return self._do_send(
            image,
            config,
            file_path=str(encoded.file_path),
            sop_class_uid=encoded.sop_class_uid,
            transfer_syntax_uid=encoded.transfer_syntax_uid,
            note=f"【降级为 Secondary Capture，新 SOP Instance UID：{encoded.sop_instance_uid}】",
            fallback_uid=encoded.sop_instance_uid,
        )

    def _do_send(
        self,
        image: ImageInstance,
        config: TransferConfig,
        *,
        file_path: str,
        sop_class_uid: str,
        transfer_syntax_uid: str,
        note: str = "",
        fallback_uid: str = "",
        scheduled: bool = False,
    ) -> SendResult:
        uid = image.sop_instance_uid
        attempt = self._attempts.create(
            TransferAttempt(
                sop_instance_uid=uid,
                target_host=config.host,
                target_port=config.port,
                calling_ae_title=config.calling_ae_title,
                called_ae_title=config.called_ae_title,
                sop_class_uid=sop_class_uid,
                transfer_syntax_uid=transfer_syntax_uid,
                config_id=config.config_id,
            ),
            scheduled=scheduled,
        )
        if attempt is None:
            return SendResult(uid, None, "已取消或已处理，未重复发送", failure_stage="queue")
        assert attempt.attempt_id is not None
        self._images.update_status(uid, ImageStatus.SENDING)

        try:
            outcome = self._scu.c_store(config, file_path, timeout=self._timeout)
        except Exception as exc:  # SCU 内部已捕获网络异常；这里兜住配置/依赖等意外，保证状态不停在 SENDING
            outcome = TransferOutcome(
                result=TransferResult.FAILED,
                failure_stage="internal",
                message=f"发送前发生异常，未完成发送：{exc}",
            )

        message = f"{note}{outcome.message}" if note else outcome.message
        retry_connection = (
            scheduled and outcome.result == TransferResult.FAILED
            and outcome.failure_stage in {"connect", "association_interrupted"}
            and not outcome.dicom_status
        )
        retry_pending = self._attempts.finish(
            attempt.attempt_id,
            result=outcome.result,
            dicom_status=outcome.dicom_status,
            failure_stage=outcome.failure_stage,
            transfer_syntax_uid=outcome.negotiated_transfer_syntax or transfer_syntax_uid,
            message=message,
            retry_connection=retry_connection,
        )

        if outcome.is_protocol_accepted:
            self._images.mark_sent(uid)
        elif image.sent:
            # 已成功送达过的图像重发失败，不能把它改回未发送
            self._images.update_status(uid, ImageStatus.SENT)
        elif outcome.result == TransferResult.UNKNOWN:
            self._images.update_status(uid, ImageStatus.UNKNOWN)
        elif not retry_connection:
            self._images.update_status(uid, ImageStatus.SEND_FAILED)

        self._audits.record(
            action="TRANSFER_SEND",
            target_type="Image",
            target_id=uid,
            result=outcome.result.value,
            summary=(
                ("定时发送 " if scheduled else "") + f"→ {config.target_summary}，状态 {outcome.dicom_status or '无'}"
                + (f"，失败阶段 {outcome.failure_stage}" if outcome.failure_stage else "")
                + ("，下轮自动重试" if retry_pending else "")
                + ("，Secondary Capture 降级" if fallback_uid else "")
            ),
        )
        return SendResult(
            sop_instance_uid=uid,
            result=outcome.result,
            message=message,
            dicom_status=outcome.dicom_status,
            failure_stage=outcome.failure_stage,
            attempt_id=attempt.attempt_id,
            # 已经是降级发送的就不再提示降级
            can_fallback_secondary_capture=outcome.can_fallback_secondary_capture and not fallback_uid,
            fallback_sop_instance_uid=fallback_uid,
            retry_pending=retry_pending,
        )

    # ---------- 降级重编码的像素来源 ----------

    @staticmethod
    def _load_source_frame(image: ImageInstance) -> CapturedFrame:
        """优先用采集时保留的处理后原图（PNG）；没有时从原 DICOM 读出同一份未压缩像素。"""
        if image.raw_image_path and LocalStorage.verify_readable(image.raw_image_path):
            width, height, rgb = decode_rgb_png(Path(image.raw_image_path).read_bytes())
            return CapturedFrame(width=width, height=height, rgb_bytes=rgb, captured_at=image.captured_at)

        import pydicom

        ds = pydicom.dcmread(image.file_path)
        rows, cols = int(ds.Rows), int(ds.Columns)
        if int(ds.SamplesPerPixel) != 3 or int(ds.BitsAllocated) != 8:
            raise ValueError("原 DICOM 不是 8 位 RGB 图像，且没有保留原图，无法重编码")
        if int(getattr(ds, "PlanarConfiguration", 0)) != 0:
            raise ValueError("原 DICOM 像素为分平面存储，且没有保留原图，无法重编码")
        raw = bytes(ds.PixelData)[: rows * cols * 3]
        if len(raw) != rows * cols * 3:
            raise ValueError("原 DICOM 像素数据不完整（可能是压缩格式），且没有保留原图，无法重编码")
        return CapturedFrame(width=cols, height=rows, rgb_bytes=raw, captured_at=image.captured_at)


def decode_rgb_png(data: bytes) -> tuple[int, int, bytes]:
    """用标准库解码 8 位 RGB / RGBA、非隔行 PNG，返回 (宽, 高, RGB 字节)。"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("原图不是 PNG 文件")
    pos = 8
    width = height = 0
    color_type = -1
    idat = bytearray()
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        tag = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            width, height, depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if depth != 8 or color_type not in (2, 6) or interlace != 0:
                raise ValueError("仅支持 8 位 RGB/RGBA、非隔行 PNG")
        elif tag == b"IDAT":
            idat.extend(body)
        elif tag == b"IEND":
            break
    if width <= 0 or height <= 0:
        raise ValueError("PNG 缺少有效的 IHDR")

    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    raw = zlib.decompress(bytes(idat))
    if len(raw) != height * (stride + 1):
        raise ValueError("PNG 像素数据长度不对")

    out = bytearray(height * stride)
    prev = bytearray(stride)
    for y in range(height):
        ftype = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)])
        for i in range(stride if ftype != 0 else 0):  # 无滤波的行直接使用
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ftype == 1:
                line[i] = (line[i] + a) & 0xFF
            elif ftype == 2:
                line[i] = (line[i] + b) & 0xFF
            elif ftype == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
            elif ftype != 0:
                raise ValueError(f"PNG 滤波类型不支持：{ftype}")
        out[y * stride : (y + 1) * stride] = line
        prev = line

    if bpp == 4:
        rgb = bytearray(width * height * 3)
        rgb[0::3] = out[0::4]
        rgb[1::3] = out[1::4]
        rgb[2::3] = out[2::4]
        return width, height, bytes(rgb)
    return width, height, bytes(out)
