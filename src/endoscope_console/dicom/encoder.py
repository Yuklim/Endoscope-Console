"""DICOM 编码与解析校验器（依赖 pydicom，PRD FR-08 / FR-09）。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from endoscope_console.capture.device_adapter import CapturedFrame
from endoscope_console.config import generate_dicom_uid
from endoscope_console.dicom.contract import (
    EXPLICIT_VR_LITTLE_ENDIAN,
    IMPLICIT_VR_LITTLE_ENDIAN,
    build_dicom_tag_plan,
)
from endoscope_console.models.domain import EndoscopicExam
from endoscope_console.models.enums import SopClassProfile
from endoscope_console.storage.local_storage import LocalStorage


@dataclass(frozen=True)
class EncodedDicomResult:
    """编码并原子落盘后的结果摘要。"""

    sop_instance_uid: str
    sop_class_uid: str
    transfer_syntax_uid: str
    file_path: Path


class DicomEncoder:
    """把 EndoscopicExam + RGB 帧编码为符合契约的 DICOM 文件并做读回校验。"""

    IMPLEMENTATION_CLASS_UID = "2.25.276841920001001"
    IMPLEMENTATION_VERSION_NAME = "ENDO_CONSOLE_01"

    def encode_and_save(
        self,
        endoscopic_exam: EndoscopicExam,
        frame: CapturedFrame,
        *,
        storage: LocalStorage,
        instance_number: int,
        profile: SopClassProfile = SopClassProfile.VL_ENDOSCOPIC,
        transfer_syntax_uid: str = EXPLICIT_VR_LITTLE_ENDIAN,
        sop_instance_uid: str | None = None,
    ) -> EncodedDicomResult:
        """构建 FileDataset、原子写入磁盘并重新解析验证关键元数据一致。"""
        pydicom, FileDataset, FileMetaDataset, UID = self._import_pydicom()
        frame.validate()
        if transfer_syntax_uid not in (
            EXPLICIT_VR_LITTLE_ENDIAN,
            IMPLICIT_VR_LITTLE_ENDIAN,
        ):
            raise ValueError(f"当前本地编码仅支持非压缩 Transfer Syntax: {transfer_syntax_uid}")

        sop_uid = sop_instance_uid or generate_dicom_uid()
        tag_plan = build_dicom_tag_plan(
            endoscopic_exam,
            sop_instance_uid=sop_uid,
            instance_number=instance_number,
            rows=frame.height,
            columns=frame.width,
            captured_at=frame.captured_at,
            profile=profile,
        )

        file_meta = FileMetaDataset()
        file_meta.MediaStorageSOPClassUID = UID(tag_plan["SOPClassUID"])
        file_meta.MediaStorageSOPInstanceUID = UID(tag_plan["SOPInstanceUID"])
        file_meta.TransferSyntaxUID = UID(transfer_syntax_uid)
        file_meta.ImplementationClassUID = UID(self.IMPLEMENTATION_CLASS_UID)
        file_meta.ImplementationVersionName = self.IMPLEMENTATION_VERSION_NAME

        ds = FileDataset(
            filename_or_obj=None,
            dataset={},
            file_meta=file_meta,
            preamble=b"\0" * 128,
        )
        ds.is_little_endian = True
        ds.is_implicit_VR = transfer_syntax_uid == IMPLICIT_VR_LITTLE_ENDIAN

        for keyword, value in tag_plan.items():
            setattr(ds, keyword, value)
        ds.PixelData = frame.rgb_bytes

        target_path = storage.build_dicom_path(
            endoscopic_exam.patient_id, endoscopic_exam.exam_id, sop_uid
        )

        def _writer(tmp_path: Path) -> None:
            ds.save_as(str(tmp_path), write_like_original=False)

        def _validator(tmp_path: Path) -> None:
            self.verify_dicom_file(
                tmp_path,
                expected_patient_id=endoscopic_exam.patient_id,
                expected_study_uid=endoscopic_exam.study_instance_uid,
                expected_sop_uid=sop_uid,
            )

        saved_path = storage.write_atomic(target_path, _writer, validator=_validator)
        return EncodedDicomResult(
            sop_instance_uid=sop_uid,
            sop_class_uid=tag_plan["SOPClassUID"],
            transfer_syntax_uid=transfer_syntax_uid,
            file_path=saved_path,
        )

    @classmethod
    def verify_dicom_file(
        cls,
        file_path: str | Path,
        *,
        expected_patient_id: str | None = None,
        expected_study_uid: str | None = None,
        expected_sop_uid: str | None = None,
    ) -> None:
        """重新读取 DICOM 文件，核对可读性、必需字段与归属一致性。"""
        pydicom, _, _, _ = cls._import_pydicom()
        ds = pydicom.dcmread(str(file_path))
        if expected_patient_id and str(ds.PatientID) != expected_patient_id:
            raise ValueError(
                f"DICOM PatientID 不一致: 文件={ds.PatientID}, 期望={expected_patient_id}"
            )
        if expected_study_uid and str(ds.StudyInstanceUID) != expected_study_uid:
            raise ValueError(
                f"DICOM StudyInstanceUID 不一致: 文件={ds.StudyInstanceUID}, 期望={expected_study_uid}"
            )
        if expected_sop_uid and str(ds.SOPInstanceUID) != expected_sop_uid:
            raise ValueError(
                f"DICOM SOPInstanceUID 不一致: 文件={ds.SOPInstanceUID}, 期望={expected_sop_uid}"
            )
        if not getattr(ds, "PixelData", None):
            raise ValueError("DICOM 文件缺少 PixelData")

    @staticmethod
    def _import_pydicom():
        try:
            import pydicom
            from pydicom.dataset import FileDataset, FileMetaDataset
            from pydicom.uid import UID
        except ImportError as exc:
            raise RuntimeError(
                "尚未安装 pydicom，请先执行 `pip install -r requirements.txt`"
            ) from exc
        return pydicom, FileDataset, FileMetaDataset, UID
