"""任务二（数据库与索引）应用服务：多条件检索、缩略图/标签读回、一致性体检与 CSV 导出。"""

from __future__ import annotations

import csv
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from endoscope_console.models.domain import AuditLog, TransferAttempt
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

    @property
    def has_issues(self) -> bool:
        return bool(self.missing_uids or self.orphan_files)

    def summary_text(self) -> str:
        return (
            f"已检查 {self.checked_images} 条图像记录："
            f"文件缺失 {len(self.missing_uids)} 条，"
            f"已恢复 {len(self.restored_uids)} 条，"
            f"目录孤儿文件 {len(self.orphan_files)} 个"
        )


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

    # ---------- 检索与统计 ----------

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
        size_bytes = path.stat().st_size if readable else 0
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
            ts_uid = (
                str(ds.file_meta.TransferSyntaxUID)
                if getattr(ds, "file_meta", None)
                and getattr(ds.file_meta, "TransferSyntaxUID", None)
                else "-"
            )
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
                "SOPClassUID": str(getattr(ds, "SOPClassUID", "-")),
                "TransferSyntaxUID": ts_uid,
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
                gray = raw[: rows * cols]
                rgb = bytearray(rows * cols * 3)
                for i, px in enumerate(gray):
                    base = i * 3
                    rgb[base] = px
                    rgb[base + 1] = px
                    rgb[base + 2] = px
                return ThumbnailFrame(width=cols, height=rows, rgb_bytes=bytes(rgb))
            return None
        except Exception:
            return None

    # ---------- 一致性体检（缺失文件标记 + 孤儿文件扫描） ----------

    def run_consistency_check(self, *, record_audit: bool = True) -> ConsistencyReport:
        """核对数据库中每条图像记录与硬盘文件的一致性（绝不静默删文件）。"""
        all_images = self._images.list_all()
        missing_uids: list[str] = []
        restored_uids: list[str] = []

        for img in all_images:
            readable = self._storage.verify_readable(img.file_path)
            if not readable:
                missing_uids.append(img.sop_instance_uid)
                if img.status != ImageStatus.FILE_MISSING:
                    self._images.update_status(
                        img.sop_instance_uid, ImageStatus.FILE_MISSING
                    )
            elif img.status == ImageStatus.FILE_MISSING:
                restored_status = ImageStatus.SENT if img.sent else ImageStatus.SAVED
                self._images.update_status(img.sop_instance_uid, restored_status)
                restored_uids.append(img.sop_instance_uid)

        known_paths = {img.file_path for img in all_images}
        orphans = self._storage.find_orphan_files(known_paths)

        report = ConsistencyReport(
            checked_images=len(all_images),
            missing_uids=missing_uids,
            restored_uids=restored_uids,
            orphan_files=orphans,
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
                    [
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
                    ]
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
