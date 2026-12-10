"""任务二（数据库与索引）应用服务：多条件检索、缩略图/标签读回、一致性体检与 CSV 导出。"""

from __future__ import annotations

import csv
import subprocess
import sys
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

from endoscope_console.models.domain import AuditLog, ImageInstance, TransferAttempt
from endoscope_console.models.enums import ImageStatus, TransferResult
from endoscope_console.storage.local_storage import LocalStorage
from endoscope_console.storage.repositories import (
    AuditRepository,
    DatabaseStats,
    ImageIndexRow,
    ImageRepository,
    TransferAttemptRepository,
)


@dataclass(frozen=True)
class ThumbnailFrame:
    """从 DICOM 文件解码出的 8-bit RGB 预览帧。"""

    width: int
    height: int
    rgb_bytes: bytes


@dataclass(frozen=True)
class ImageDetail:
    """单张图像的完整追溯详情（数据库索引 + 磁盘可读性 + DICOM 读回标签 + 发送历史）。"""

    index_row: ImageIndexRow
    file_readable: bool
    file_size_bytes: int
    dicom_tags: dict[str, str] = field(default_factory=dict)
    dicom_parse_error: str = ""
    transfer_attempts: list[TransferAttempt] = field(default_factory=list)


@dataclass(frozen=True)
class ConsistencyReport:
    """数据库索引与本地存储目录的一致性体检结果（PRD FR-09 / FR-10）。"""

    checked_images: int
    missing_uids: list[str]
    restored_uids: list[str]
    orphan_files: list[Path]
    # 每条异常图像的具体原因（文件不存在 / 不是有效 DICOM / UID 不一致）
    missing_reasons: dict[str, str] = field(default_factory=dict)
    # 写盘中途崩溃留下的 .dcm.tmp 临时文件（只报告，不删除）
    temp_files: list[Path] = field(default_factory=list)
    # 启动时发现并改为 UNKNOWN 的中断发送记录条数
    interrupted_transfers: int = 0

    @property
    def has_issues(self) -> bool:
        return bool(
            self.missing_uids
            or self.orphan_files
            or self.temp_files
            or self.interrupted_transfers
        )

    def summary_text(self) -> str:
        text = (
            f"已检查 {self.checked_images} 条图像记录："
            f"文件缺失 {len(self.missing_uids)} 条，"
            f"已恢复 {len(self.restored_uids)} 条，"
            f"目录孤儿文件 {len(self.orphan_files)} 个"
        )
        if self.temp_files:
            text += f"，残留临时文件 {len(self.temp_files)} 个"
        if self.interrupted_transfers:
            text += f"，中断的发送 {self.interrupted_transfers} 条（结果待核查）"
        return text


_THUMBNAIL_CACHE_LIMIT = 512

INTERRUPTED_TRANSFER_MESSAGE = (
    "程序在发送过程中退出，无法确认对端是否已接收，请向接收端核查后再决定是否重发"
)


def _csv_safe_row(values: list[object]) -> list[object]:
    """以 = + @ 等开头的文本在 Excel 里会被当成公式执行，前面加单引号让它按文本显示。"""
    safe: list[object] = []
    for v in values:
        if isinstance(v, str) and v[:1] in ("=", "+", "@", "\t", "\r"):
            safe.append("'" + v)
        else:
            safe.append(v)
    return safe


def _uid_with_name(uid) -> str:
    """UID 后面附上标准名称，如 ``1.2.840.10008.5.1.4.1.1.77.1.1（VL Endoscopic Image Storage）``。"""
    if not uid:
        return "-"
    text = str(uid)
    name = getattr(uid, "name", "") or ""
    return f"{text}（{name}）" if name and name != text else text


class ImageIndexService:
    """数据库管理、影像索引查询与文件一致性维护服务。"""

    def __init__(
        self,
        *,
        images: ImageRepository,
        transfer_attempts: TransferAttemptRepository,
        audits: AuditRepository,
        local_storage: LocalStorage,
    ) -> None:
        self._images = images
        self._attempts = transfer_attempts
        self._audits = audits
        self._storage = local_storage
        # (路径, 修改时间, 大小) -> 缩略图；文件被替换后键变化，自动失效
        self._thumbnail_cache: dict[tuple[str, int, int], ThumbnailFrame | None] = {}

    # ---------- 检索与统计 ----------

    @staticmethod
    def _normalize_date(text: str, label: str) -> str:
        value = text.strip()
        if not value:
            return ""
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            raise ValueError(f"{label}格式不对：「{value}」，请按 YYYY-MM-DD 填写，例如 2026-12-01") from None

    @classmethod
    def _normalize_date_range(cls, date_from: str, date_to: str) -> tuple[str, str]:
        df = cls._normalize_date(date_from, "开始日期")
        dt = cls._normalize_date(date_to, "结束日期")
        if df and dt and df > dt:
            raise ValueError(f"开始日期 {df} 晚于结束日期 {dt}")
        return df, dt

    def search_images(
        self,
        *,
        patient_keyword: str = "",
        exam_id: str = "",
        status: ImageStatus | None = None,
        sent: bool | None = None,
        date_from: str = "",
        date_to: str = "",
    ) -> list[ImageIndexRow]:
        """日期格式不合法或起止颠倒时抛 ValueError，不静默返回空结果。"""
        date_from, date_to = self._normalize_date_range(date_from, date_to)
        return self._images.search_index(
            patient_keyword=patient_keyword,
            exam_id=exam_id,
            status=status,
            sent=sent,
            date_from=date_from,
            date_to=date_to,
        )

    def get_database_stats(self) -> DatabaseStats:
        return self._images.get_stats()

    def list_audit_logs(self, limit: int = 200) -> list[AuditLog]:
        return self._audits.list_recent(limit=limit)

    # ---------- 单图追溯、DICOM 读回与缩略图 ----------

    def get_image_detail(self, sop_instance_uid: str) -> ImageDetail | None:
        index_row = self._images.get_index_row(sop_instance_uid)
        if index_row is None:
            return None

        path = Path(index_row.image.file_path)
        readable = self._storage.verify_readable(path)
        size_bytes = 0
        if readable:
            try:
                size_bytes = path.stat().st_size
            except OSError:  # 检查与读取之间文件被删
                readable = False
        tags: dict[str, str] = {}
        parse_err = ""

        if readable:
            tags, parse_err = self._read_dicom_tags(path)
        else:
            parse_err = "本地 DICOM 文件缺失或不可读"

        attempts = self._attempts.list_by_image(sop_instance_uid)
        return ImageDetail(
            index_row=index_row,
            file_readable=readable,
            file_size_bytes=size_bytes,
            dicom_tags=tags,
            dicom_parse_error=parse_err,
            transfer_attempts=attempts,
        )

    @staticmethod
    def _read_dicom_tags(file_path: Path) -> tuple[dict[str, str], str]:
        try:
            import pydicom

            ds = pydicom.dcmread(str(file_path), stop_before_pixels=True)
            rows = getattr(ds, "Rows", "-")
            cols = getattr(ds, "Columns", "-")
            tags = {
                "PatientID": str(getattr(ds, "PatientID", "-")),
                "PatientName": str(getattr(ds, "PatientName", "-")),
                "PatientSex": str(getattr(ds, "PatientSex", "-")) or "-",
                "PatientBirthDate": str(getattr(ds, "PatientBirthDate", "-")) or "-",
                "StudyInstanceUID": str(getattr(ds, "StudyInstanceUID", "-")),
                "SeriesInstanceUID": str(getattr(ds, "SeriesInstanceUID", "-")),
                "SOPInstanceUID": str(getattr(ds, "SOPInstanceUID", "-")),
                "SOPClassUID": _uid_with_name(getattr(ds, "SOPClassUID", None)),
                "TransferSyntaxUID": _uid_with_name(
                    getattr(ds.file_meta, "TransferSyntaxUID", None)
                    if getattr(ds, "file_meta", None) else None
                ),
                "Modality": str(getattr(ds, "Modality", "-")),
                "Resolution": f"{cols} x {rows}",
                "PhotometricInterpretation": str(
                    getattr(ds, "PhotometricInterpretation", "-")
                ),
            }
            return tags, ""
        except Exception as exc:
            return {}, f"DICOM 标签解析失败: {exc}"

    @staticmethod
    def load_dicom_rgb(file_path: str | Path) -> ThumbnailFrame | None:
        """从本地 DICOM 文件安全读取 RGB 8-bit 图像帧用于缩略图渲染。"""
        path = Path(file_path)
        if not LocalStorage.verify_readable(path):
            return None
        try:
            import pydicom

            ds = pydicom.dcmread(str(path))
            rows = int(getattr(ds, "Rows", 0))
            cols = int(getattr(ds, "Columns", 0))
            samples = int(getattr(ds, "SamplesPerPixel", 0))
            bits = int(getattr(ds, "BitsAllocated", 0))
            raw = getattr(ds, "PixelData", None)
            if rows <= 0 or cols <= 0 or bits != 8 or not raw:
                return None

            if samples == 3 and len(raw) >= rows * cols * 3:
                return ThumbnailFrame(
                    width=cols,
                    height=rows,
                    rgb_bytes=bytes(raw[: rows * cols * 3]),
                )
            if samples == 1 and len(raw) >= rows * cols:
                import numpy as np

                gray = np.frombuffer(raw, dtype=np.uint8, count=rows * cols)
                rgb = np.repeat(gray, 3)
                return ThumbnailFrame(width=cols, height=rows, rgb_bytes=rgb.tobytes())
            return None
        except Exception:
            return None

    def file_exists_and_readable(self, file_path: str | Path) -> bool:
        return self._storage.verify_readable(file_path)

    def get_thumbnail(self, file_path: str | Path) -> ThumbnailFrame | None:
        """带缓存的缩略图读取：列表每次刷新不再把所有 DICOM 文件整个重读一遍。

        返回 None 表示文件缺失或像素无法解码（例如 JPEG 压缩而本机没有解码库），
        调用方应先用 verify_readable 区分这两种情况。
        """
        path = Path(file_path)
        try:
            st = path.stat()
        except OSError:
            return None
        key = (str(path), st.st_mtime_ns, st.st_size)
        if key in self._thumbnail_cache:
            return self._thumbnail_cache[key]
        frame = self.load_dicom_rgb(path)
        if len(self._thumbnail_cache) >= _THUMBNAIL_CACHE_LIMIT:
            self._thumbnail_cache.clear()
        self._thumbnail_cache[key] = frame
        return frame

    # ---------- 一致性体检（缺失文件标记 + 孤儿文件扫描） ----------

    def _file_problem(self, img: ImageInstance) -> str:
        """返回文件的问题描述；文件正常时返回空字符串。

        只看"文件存在且非空"不够：被截断、被覆盖成别的内容、或换成另一张图的文件
        也会通过。这里再读一次 DICOM 头（不读像素），核对 SOP Instance UID。
        """
        if not self._storage.verify_readable(img.file_path):
            return "文件不存在或不可读"
        try:
            import pydicom

            ds = pydicom.dcmread(img.file_path, stop_before_pixels=True)
        except Exception:
            return "文件已损坏，不是有效的 DICOM 文件"
        file_uid = str(getattr(ds, "SOPInstanceUID", ""))
        if file_uid != img.sop_instance_uid:
            return f"文件内 SOP Instance UID（{file_uid or '空'}）与数据库记录不一致"
        return ""

    def _status_before_missing(self, img: ImageInstance) -> ImageStatus:
        """文件恢复后，按 sent 标志和最近一次发送结果还原状态，不把"发送失败"抹成"已保存"。"""
        if img.sent:
            return ImageStatus.SENT
        attempts = self._attempts.list_by_image(img.sop_instance_uid)
        if attempts:
            last = attempts[-1].result
            if last == TransferResult.FAILED:
                return ImageStatus.SEND_FAILED
            if last in (TransferResult.UNKNOWN, TransferResult.SENDING):
                return ImageStatus.UNKNOWN
        return ImageStatus.SAVED

    def recover_interrupted_transfers(self) -> int:
        """把上次运行遗留的 SENDING 记录改为 UNKNOWN（PRD FR-14：无法确认的不显示为成功，也不显示为发送中）。

        只能在启动时、发送线程还没开始前调用；运行中调用会误伤正在进行的发送。
        """
        unfinished = self._attempts.list_unfinished()
        for attempt in unfinished:
            assert attempt.attempt_id is not None
            self._attempts.finish(
                attempt.attempt_id,
                result=TransferResult.UNKNOWN,
                failure_stage="interrupted",
                transfer_syntax_uid=attempt.transfer_syntax_uid,
                message=INTERRUPTED_TRANSFER_MESSAGE,
            )
        for img in self._images.list_all():
            if img.status == ImageStatus.SENDING:
                self._images.update_status(img.sop_instance_uid, ImageStatus.UNKNOWN)
        return len(unfinished)

    def run_startup_self_check(self) -> ConsistencyReport:
        """启动自检：先处理中断的发送，再做文件一致性体检；有异常才写日志。"""
        interrupted = self.recover_interrupted_transfers()
        report = self.run_consistency_check(record_audit=False)
        report = replace(report, interrupted_transfers=interrupted)
        if report.has_issues:
            self._audits.record(
                action="STARTUP_SELF_CHECK",
                target_type="Storage",
                target_id=str(self._storage.root_dir),
                result="WARN",
                summary=report.summary_text(),
            )
        return report

    def run_consistency_check(self, *, record_audit: bool = True) -> ConsistencyReport:
        """核对数据库中每条图像记录与硬盘文件的一致性（绝不静默删文件）。"""
        all_images = self._images.list_all()
        missing_uids: list[str] = []
        missing_reasons: dict[str, str] = {}
        restored_uids: list[str] = []

        for img in all_images:
            problem = self._file_problem(img)
            if problem:
                missing_uids.append(img.sop_instance_uid)
                missing_reasons[img.sop_instance_uid] = problem
                if img.status != ImageStatus.FILE_MISSING:
                    self._images.update_status(
                        img.sop_instance_uid, ImageStatus.FILE_MISSING
                    )
            elif img.status == ImageStatus.FILE_MISSING:
                self._images.update_status(
                    img.sop_instance_uid, self._status_before_missing(img)
                )
                restored_uids.append(img.sop_instance_uid)

        known_paths = {img.file_path for img in all_images}
        orphans = self._storage.find_orphan_files(known_paths)
        temp_files = (
            sorted(self._storage.root_dir.rglob("*.dcm.tmp"))
            if self._storage.root_dir.exists()
            else []
        )

        report = ConsistencyReport(
            checked_images=len(all_images),
            missing_uids=missing_uids,
            restored_uids=restored_uids,
            orphan_files=orphans,
            missing_reasons=missing_reasons,
            temp_files=temp_files,
        )
        if record_audit:
            self._audits.record(
                action="CONSISTENCY_CHECK",
                target_type="Storage",
                target_id=str(self._storage.root_dir),
                result="WARN" if report.has_issues else "SUCCESS",
                summary=report.summary_text(),
            )
        return report

    # ---------- 传输记录导出 CSV（PRD FR-17） ----------

    def export_transfer_records_csv(
        self,
        output_path: str | Path,
        *,
        patient_keyword: str = "",
        exam_id: str = "",
        result: TransferResult | None = None,
        date_from: str = "",
        date_to: str = "",
    ) -> int:
        """导出筛选后的传输尝试记录为 UTF-8-SIG CSV（Excel 直接可读中文），返回导出条数。"""
        date_from, date_to = self._normalize_date_range(date_from, date_to)
        rows = self._attempts.list_for_export(
            patient_keyword=patient_keyword,
            exam_id=exam_id,
            result=result,
            date_from=date_from,
            date_to=date_to,
        )
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        headers = [
            "尝试ID",
            "SOP Instance UID",
            "患者ID",
            "患者姓名",
            "检查ID",
            "Study Instance UID",
            "目标主机",
            "目标端口",
            "Calling AE",
            "Called AE",
            "SOP Class UID",
            "Transfer Syntax UID",
            "开始时间",
            "结束时间",
            "结果",
            "DICOM状态码",
            "失败阶段",
            "结果说明",
        ]
        with out.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for item in rows:
                writer.writerow(
                    _csv_safe_row([
                        item.attempt_id,
                        item.sop_instance_uid,
                        item.patient_id,
                        item.patient_name,
                        item.exam_id,
                        item.study_instance_uid,
                        item.target_host,
                        item.target_port,
                        item.calling_ae_title,
                        item.called_ae_title,
                        item.sop_class_uid,
                        item.transfer_syntax_uid,
                        item.started_at,
                        item.finished_at,
                        item.result,
                        item.dicom_status,
                        item.failure_stage,
                        item.message,
                    ])
                )

        self._audits.record(
            action="EXPORT_TRANSFER_CSV",
            target_type="TransferAttempt",
            target_id=out.name,
            result="SUCCESS",
            summary=f"导出传输记录 {len(rows)} 条",
        )
        return len(rows)

    # ---------- 系统文件管理器定位 ----------

    @staticmethod
    def reveal_in_file_manager(file_path: str | Path) -> bool:
        """在 macOS Finder / Windows 资源管理器中选中定位对应 DICOM 文件。"""
        path = Path(file_path)
        if not path.exists():
            return False
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", "-R", str(path)])
            elif sys.platform.startswith("win"):
                subprocess.Popen(["explorer", "/select,", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path.parent)])
            return True
        except OSError:
            return False
