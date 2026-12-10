"""任务二采集编排服务（PRD FR-04 ~ FR-09）。

负责：采集门禁校验、取帧并应用当前生效的亮度/对比度、技师确认前的「待确认」
状态（不落盘不入库）、确认后的 DICOM 原子落盘与索引入库，以及放弃时的脱敏审计。
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from endoscope_console.capture.device_adapter import CapturedFrame, DeviceAdapter
from endoscope_console.capture.image_processing import adjust_brightness_contrast_bytes
from endoscope_console.config import (
    BRIGHTNESS_DEFAULT,
    CONTRAST_DEFAULT,
    DEFAULT_RAW_DIR,
    generate_dicom_uid,
    now_iso,
)
from endoscope_console.dicom.contract import EXPLICIT_VR_LITTLE_ENDIAN
from endoscope_console.dicom.encoder import DicomEncoder
from endoscope_console.models.domain import EndoscopicExam, ImageInstance
from endoscope_console.models.enums import ImageStatus, SopClassProfile
from endoscope_console.state.session import ExamSession
from endoscope_console.storage.local_storage import LocalStorage
from endoscope_console.storage.repositories import AuditRepository, ImageRepository


@dataclass(frozen=True)
class PendingCapture:
    """待技师确认的采集帧：尚未写 DICOM、尚未写入 SQLite 索引。"""

    exam: EndoscopicExam
    frame: CapturedFrame  # 已应用亮度/对比度后的像素，与预览一致
    brightness: int = BRIGHTNESS_DEFAULT
    contrast: int = CONTRAST_DEFAULT


class CaptureService:
    """采集应用服务（UI 唯一入口，负责门禁、调参、待确认与确认落盘的一致性）。"""

    def __init__(
        self,
        *,
        session: ExamSession,
        images: ImageRepository,
        storage: LocalStorage,
        audits: AuditRepository | None = None,
        encoder: DicomEncoder | None = None,
        raw_dir: str | Path = DEFAULT_RAW_DIR,
    ) -> None:
        self._session = session
        self._images = images
        self._storage = storage
        self._audits = audits
        self._encoder = encoder or DicomEncoder()
        self._raw_dir = Path(raw_dir)

    @property
    def session(self) -> ExamSession:
        return self._session

    def capture(
        self,
        adapter: DeviceAdapter,
        *,
        brightness: int = BRIGHTNESS_DEFAULT,
        contrast: int = CONTRAST_DEFAULT,
    ) -> PendingCapture:
        """取一帧并应用亮度/对比度，停留在「待确认」状态（不写 DICOM、不入库）。"""
        exam = self._session.require_confirmed_exam()

        raw_frame = adapter.read_frame()
        adjusted = adjust_brightness_contrast_bytes(
            raw_frame.rgb_bytes, brightness, contrast
        )
        processed = CapturedFrame(
            width=raw_frame.width,
            height=raw_frame.height,
            rgb_bytes=adjusted,
            captured_at=raw_frame.captured_at,
        )
        processed.validate()
        return PendingCapture(
            exam=exam,
            frame=processed,
            brightness=brightness,
            contrast=contrast,
        )

    def confirm_capture(self, pending: PendingCapture) -> ImageInstance:
        """确认采集：原子写入 DICOM、保留处理后原图，并写入初始索引（sent=0）。"""
        exam = self._session.require_confirmed_exam()
        if exam.exam_id != pending.exam.exam_id:
            raise RuntimeError("采集上下文已切换，请重新采集后再确认")

        sop_uid = generate_dicom_uid()
        instance_number = self._images.next_instance_number(exam.exam_id)

        encoded = None
        raw_path: Path | None = None
        try:
            encoded = self._encoder.encode_and_save(
                exam,
                pending.frame,
                storage=self._storage,
                instance_number=instance_number,
                profile=SopClassProfile.VL_ENDOSCOPIC,
                transfer_syntax_uid=EXPLICIT_VR_LITTLE_ENDIAN,
                sop_instance_uid=sop_uid,
            )
            raw_path = self._write_raw_image(exam, sop_uid, pending.frame)

            image = ImageInstance(
                sop_instance_uid=sop_uid,
                exam_id=exam.exam_id,
                patient_id=exam.patient_id,
                series_instance_uid=exam.series_instance_uid,
                instance_number=instance_number,
                sop_class_uid=encoded.sop_class_uid,
                transfer_syntax_uid=encoded.transfer_syntax_uid,
                file_path=str(encoded.file_path),
                raw_image_path=str(raw_path) if raw_path else None,
                brightness=pending.brightness,
                contrast=pending.contrast,
                captured_at=pending.frame.captured_at,
                saved_at=now_iso(),
                status=ImageStatus.SAVED,
                sent=False,
            )
            saved = self._images.create(image)
        except Exception as exc:
            # 落盘后入库失败：清理已写文件避免孤儿，数据库不产生成功记录
            if raw_path is not None:
                self._remove_if_exists(raw_path)
            if encoded is not None:
                self._remove_if_exists(encoded.file_path)
            if self._audits is not None:
                self._audits.record(
                    action="IMAGE_SAVE",
                    target_type="Image",
                    target_id=sop_uid,
                    result="FAIL",
                    summary=str(exc),
                )
            raise

        if self._audits is not None:
            self._audits.record(
                action="IMAGE_SAVE",
                target_type="Image",
                target_id=sop_uid,
                result="SUCCESS",
                summary=f"采集保存 DICOM：患者 {exam.patient_id} / 检查 {exam.exam_id}",
            )
        return saved

    def discard_capture(self, pending: PendingCapture) -> None:
        """技师放弃采集：不落盘、不入库，仅记录脱敏审计日志。"""
        if self._audits is not None:
            self._audits.record(
                action="IMAGE_DISCARD",
                target_type="Image",
                target_id="-",
                result="SUCCESS",
                summary="技师放弃采集图像（未落盘未入库）",
            )

    def _write_raw_image(
        self, exam: EndoscopicExam, sop_uid: str, frame: CapturedFrame
    ) -> Path:
        """保留处理后原图（亮度/对比度已应用），供 Secondary Capture 降级重编码。"""
        raw_path = self._raw_dir / exam.patient_id / exam.exam_id / f"{sop_uid}.png"
        png_bytes = _encode_rgb_png(frame.rgb_bytes, frame.width, frame.height)

        def _writer(tmp_path: Path) -> None:
            tmp_path.write_bytes(png_bytes)

        return self._storage.write_atomic(raw_path, _writer)

    @staticmethod
    def _remove_if_exists(path: str | Path | None) -> None:
        if not path:
            return
        try:
            target = Path(path)
            if target.exists():
                target.unlink()
        except OSError:
            pass


def _encode_rgb_png(rgb_bytes: bytes, width: int, height: int) -> bytes:
    """纯标准库将 RGB8 字节流编码为无压缩真彩 PNG（无 OpenCV/PIL 依赖，便于无硬件单测）。"""
    if len(rgb_bytes) != width * height * 3:
        raise ValueError("RGB 字节长度与尺寸不匹配")

    def _chunk(tag: bytes, data: bytes) -> bytes:
        payload = struct.pack(">I", len(data)) + tag + data
        return payload + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    stride = width * 3
    scanlines = bytearray()
    for y in range(height):
        scanlines.append(0)  # 每行前缀滤波字节：None
        scanlines.extend(rgb_bytes[y * stride : (y + 1) * stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8bit RGB truecolor
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(scanlines), 9))
        + _chunk(b"IEND", b"")
    )
