"""DICOM 契约常量、标签规划与 C-STORE 状态码解释（PRD 第 6 章）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from endoscope_console.config import (
    PROTOCOL_SUCCESS_MESSAGE,
    PROTOCOL_WARNING_MESSAGE,
)
from endoscope_console.models.domain import EndoscopicExam
from endoscope_console.models.enums import SopClassProfile, TransferResult

# SOP Class UIDs
VERIFICATION_SOP_CLASS = "1.2.840.10008.1.1"
VL_ENDOSCOPIC_IMAGE_STORAGE = "1.2.840.10008.5.1.4.1.1.77.1.1"
SECONDARY_CAPTURE_IMAGE_STORAGE = "1.2.840.10008.5.1.4.1.1.7"

# Transfer Syntax UIDs（按优先级排序，发送时动态协商，不写死单一组合）
EXPLICIT_VR_LITTLE_ENDIAN = "1.2.840.10008.1.2.1"
IMPLICIT_VR_LITTLE_ENDIAN = "1.2.840.10008.1.2"
JPEG_BASELINE_PROCESS_1 = "1.2.840.10008.1.2.4.50"

REQUIRED_TRANSFER_SYNTAXES: tuple[str, ...] = (
    EXPLICIT_VR_LITTLE_ENDIAN,
    IMPLICIT_VR_LITTLE_ENDIAN,
)
ALL_TRANSFER_SYNTAXES: tuple[str, ...] = (
    EXPLICIT_VR_LITTLE_ENDIAN,
    IMPLICIT_VR_LITTLE_ENDIAN,
    JPEG_BASELINE_PROCESS_1,
)

DEFAULT_MODALITY = "ES"
DEFAULT_CHARSET = "ISO_IR 192"
IMAGE_TYPE_ORIGINAL = ["ORIGINAL", "PRIMARY"]


def resolve_sop_class_uid(profile: SopClassProfile) -> str:
    if profile == SopClassProfile.VL_ENDOSCOPIC:
        return VL_ENDOSCOPIC_IMAGE_STORAGE
    if profile == SopClassProfile.SECONDARY_CAPTURE:
        return SECONDARY_CAPTURE_IMAGE_STORAGE
    raise ValueError(f"不支持的 SOP Class 档位: {profile}")


def _split_iso_datetime(iso_str: str) -> tuple[str, str]:
    dt = datetime.fromisoformat(iso_str)
    return dt.strftime("%Y%m%d"), dt.strftime("%H%M%S")


def build_dicom_tag_plan(
    endoscopic_exam: EndoscopicExam,
    *,
    sop_instance_uid: str,
    instance_number: int,
    rows: int,
    columns: int,
    captured_at: str,
    profile: SopClassProfile = SopClassProfile.VL_ENDOSCOPIC,
) -> dict[str, Any]:
    """根据 EndoscopicExam 构造标准 DICOM 标签字典，并执行强制完整性校验。"""
    endoscopic_exam.validate()
    if not sop_instance_uid.strip():
        raise ValueError("缺少必需元数据: SOPInstanceUID")
    if rows <= 0 or columns <= 0:
        raise ValueError(f"无效图像尺寸: {columns}x{rows}")
    if instance_number < 1:
        raise ValueError(f"InstanceNumber 必须 >= 1: {instance_number}")

    study_date, study_time = _split_iso_datetime(endoscopic_exam.exam_datetime)
    content_date, content_time = _split_iso_datetime(captured_at)
    sop_class_uid = resolve_sop_class_uid(profile)

    tags: dict[str, Any] = {
        "SpecificCharacterSet": DEFAULT_CHARSET,
        "ImageType": list(IMAGE_TYPE_ORIGINAL),
        "SOPClassUID": sop_class_uid,
        "SOPInstanceUID": sop_instance_uid,
        "StudyDate": study_date,
        "StudyTime": study_time,
        "ContentDate": content_date,
        "ContentTime": content_time,
        "Modality": DEFAULT_MODALITY,
        "PatientName": endoscopic_exam.patient_name,
        "PatientID": endoscopic_exam.patient_id,
        "PatientBirthDate": endoscopic_exam.patient_birth_date,
        "PatientSex": endoscopic_exam.patient_sex,
        "StudyInstanceUID": endoscopic_exam.study_instance_uid,
        "SeriesInstanceUID": endoscopic_exam.series_instance_uid,
        "StudyID": endoscopic_exam.exam_id,
        "SeriesNumber": "1",
        "InstanceNumber": str(instance_number),
        "StudyDescription": endoscopic_exam.exam_type,
        "BodyPartExamined": endoscopic_exam.body_part,
        "OperatorsName": endoscopic_exam.operator_name,
        "SamplesPerPixel": 3,
        "PhotometricInterpretation": "RGB",
        "PlanarConfiguration": 0,
        "Rows": rows,
        "Columns": columns,
        "BitsAllocated": 8,
        "BitsStored": 8,
        "HighBit": 7,
        "PixelRepresentation": 0,
    }
    if profile == SopClassProfile.SECONDARY_CAPTURE:
        tags["ConversionType"] = "WSD"  # Workstation digitized
    return tags


def interpret_c_store_status(status_code: int | None) -> tuple[TransferResult, str, str]:
    """将 DICOM C-STORE 状态码映射为 (TransferResult, hex_code, 界面提示文案)。"""
    if status_code is None:
        return (
            TransferResult.UNKNOWN,
            "",
            "未收到对端明确状态响应（状态待确认，请核查网络或 PACS 侧记录）",
        )
    hex_code = f"0x{status_code:04X}"
    if status_code == 0x0000:
        return (TransferResult.SUCCESS, hex_code, PROTOCOL_SUCCESS_MESSAGE)
    if 0xB000 <= status_code <= 0xBFFF:
        return (
            TransferResult.WARNING,
            hex_code,
            f"{PROTOCOL_WARNING_MESSAGE}（状态码 {hex_code}）",
        )
    known_errors = {
        0x0110: "对端处理失败（Processing Failure），本地文件已保留可重试",
        0xA700: "对端资源不足（Out of Resources），请稍后重试",
        0xA900: "数据集与 SOP Class 不匹配（Data Set does not match SOP Class），请检查 SOP Class 配置",
        0xC000: "对端无法解析该 DICOM 对象（Cannot understand）",
    }
    msg = known_errors.get(
        status_code, f"对端拒绝或返回失败状态（{hex_code}），本地文件已保留可重试"
    )
    return (TransferResult.FAILED, hex_code, msg)
