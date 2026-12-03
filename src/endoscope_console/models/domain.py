"""领域实体与任务一核心内存对象 EndoscopicExam。"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from endoscope_console.config import (
    BRIGHTNESS_DEFAULT,
    BRIGHTNESS_MAX,
    BRIGHTNESS_MIN,
    CONTRAST_DEFAULT,
    CONTRAST_MAX,
    CONTRAST_MIN,
    now_iso,
)
from endoscope_console.models.enums import ImageStatus, TransferResult

_VALID_SEX_VALUES = {"", "M", "F", "O"}
_DATE_YYYYMMDD_RE = re.compile(r"^\d{8}$")
_AE_TITLE_RE = re.compile(r"^[\x20-\x5b\x5d-\x7e]{1,16}$")  # 1~16 可打印 ASCII，禁止反斜杠


@dataclass
class Patient:
    """患者档案实体（对应 patients 表与 DICOM Patient Module）。"""

    patient_id: str
    name: str
    sex: str = ""
    birth_date: str = ""  # YYYYMMDD 或空字符串
    created_at: str = field(default_factory=now_iso)
    updated_at: str = field(default_factory=now_iso)

    def validate(self) -> None:
        if not self.patient_id or not self.patient_id.strip():
            raise ValueError("患者 ID 不能为空")
        if not self.name or not self.name.strip():
            raise ValueError("患者姓名为必填字段")
        sex_norm = self.sex.strip().upper()
        if sex_norm not in _VALID_SEX_VALUES:
            raise ValueError(f"患者性别仅支持空、M、F、O，当前值: {self.sex!r}")
        self.sex = sex_norm
        birth_norm = self.birth_date.strip().replace("-", "")
        if birth_norm and not _DATE_YYYYMMDD_RE.match(birth_norm):
            raise ValueError(
                f"出生日期格式应为 YYYYMMDD（或 YYYY-MM-DD），当前值: {self.birth_date!r}"
            )
        self.birth_date = birth_norm
        self.name = self.name.strip()


@dataclass
class Exam:
    """检查记录实体（对应 exams 表与 DICOM Study/Series 信息）。"""

    exam_id: str
    patient_id: str
    study_instance_uid: str
    series_instance_uid: str
    exam_datetime: str = field(default_factory=now_iso)
    exam_type: str = ""
    body_part: str = ""
    operator_name: str = ""

    def validate(self) -> None:
        if not self.exam_id or not self.exam_id.strip():
            raise ValueError("检查 ID 不能为空")
        if not self.patient_id or not self.patient_id.strip():
            raise ValueError("检查必须关联有效的患者 ID")
        if not self.study_instance_uid or not self.study_instance_uid.strip():
            raise ValueError("Study Instance UID 不能为空")
        if self.study_instance_uid == self.exam_id:
            raise ValueError("Study Instance UID 不能直接使用本地检查 ID")
        if not self.series_instance_uid or not self.series_instance_uid.strip():
            raise ValueError("Series Instance UID 不能为空")


@dataclass
class EndoscopicExam:
    """任务一核心内存对象：聚合患者档案与本次检查的采集上下文。

    程序运行期间常驻于 ExamSession 内存中：
    - 任务一（界面录入）构造并更新该对象；
    - 任务二（采集与存图）读取该对象以写入 DICOM 元数据与 SQLite 关联；
    - confirmed 为 True 后方允许触发图像采集（PRD FR-03）。
    """

    patient: Patient
    exam: Exam
    confirmed: bool = False
    confirmed_at: str | None = None

    def validate(self) -> None:
        self.patient.validate()
        self.exam.validate()
        if self.exam.patient_id != self.patient.patient_id:
            raise ValueError(
                f"上下文归属冲突：Exam.patient_id({self.exam.patient_id}) "
                f"!= Patient.patient_id({self.patient.patient_id})"
            )

    @property
    def patient_id(self) -> str:
        return self.patient.patient_id

    @property
    def patient_name(self) -> str:
        return self.patient.name

    @property
    def patient_sex(self) -> str:
        return self.patient.sex

    @property
    def patient_birth_date(self) -> str:
        return self.patient.birth_date

    @property
    def exam_id(self) -> str:
        return self.exam.exam_id

    @property
    def study_instance_uid(self) -> str:
        return self.exam.study_instance_uid

    @property
    def series_instance_uid(self) -> str:
        return self.exam.series_instance_uid

    @property
    def exam_datetime(self) -> str:
        return self.exam.exam_datetime

    @property
    def exam_type(self) -> str:
        return self.exam.exam_type

    @property
    def body_part(self) -> str:
        return self.exam.body_part

    @property
    def operator_name(self) -> str:
        return self.exam.operator_name

    def summary_text(self) -> str:
        """用于界面顶部常驻上下文栏的简要展示。"""
        state = "已确认" if self.confirmed else "待确认"
        return (
            f"[{state}] 患者: {self.patient_name} ({self.patient_id}) | "
            f"检查: {self.exam_id} ({self.exam_datetime})"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "patient": asdict(self.patient),
            "exam": asdict(self.exam),
            "confirmed": self.confirmed,
            "confirmed_at": self.confirmed_at,
        }


@dataclass
class ImageInstance:
    """已采集图像实例记录（任务二写入、任务三读取并更新 sent 标志）。"""

    sop_instance_uid: str
    exam_id: str
    patient_id: str
    series_instance_uid: str
    instance_number: int
    sop_class_uid: str
    transfer_syntax_uid: str
    file_path: str
    raw_image_path: str | None = None
    brightness: int = BRIGHTNESS_DEFAULT
    contrast: int = CONTRAST_DEFAULT
    captured_at: str = field(default_factory=now_iso)
    saved_at: str = field(default_factory=now_iso)
    status: ImageStatus = ImageStatus.SAVED
    sent: bool = False

    def validate(self) -> None:
        if not self.sop_instance_uid.strip():
            raise ValueError("SOP Instance UID 不能为空")
        if not self.exam_id.strip() or not self.patient_id.strip():
            raise ValueError("图像必须关联有效的患者 ID 与检查 ID")
        if not self.file_path.strip():
            raise ValueError("DICOM 文件路径不能为空")
        if not (BRIGHTNESS_MIN <= self.brightness <= BRIGHTNESS_MAX):
            raise ValueError(f"亮度超出范围 [{BRIGHTNESS_MIN}, {BRIGHTNESS_MAX}]")
        if not (CONTRAST_MIN <= self.contrast <= CONTRAST_MAX):
            raise ValueError(f"对比度超出范围 [{CONTRAST_MIN}, {CONTRAST_MAX}]")


@dataclass
class TransferConfig:
    """PACS 接收端连接配置（PRD FR-11）。"""

    host: str
    port: int
    calling_ae_title: str
    called_ae_title: str
    name: str = "默认接收端"
    config_id: int | None = None
    is_active: bool = True
    updated_at: str = field(default_factory=now_iso)

    def validate(self) -> None:
        if not self.host or not self.host.strip():
            raise ValueError("接收端主机地址不能为空")
        if not isinstance(self.port, int) or not (1 <= self.port <= 65535):
            raise ValueError(f"接收端端口必须在 1~65535 之间，当前值: {self.port!r}")
        if not _AE_TITLE_RE.match(self.calling_ae_title.strip()):
            raise ValueError(
                f"Calling AE Title 无效（须 1~16 位可见 ASCII 且不含反斜杠）: {self.calling_ae_title!r}"
            )
        if not _AE_TITLE_RE.match(self.called_ae_title.strip()):
            raise ValueError(
                f"Called AE Title 无效（须 1~16 位可见 ASCII 且不含反斜杠）: {self.called_ae_title!r}"
            )
        self.host = self.host.strip()
        self.calling_ae_title = self.calling_ae_title.strip()
        self.called_ae_title = self.called_ae_title.strip()

    @property
    def target_summary(self) -> str:
        return f"{self.host}:{self.port} / AE={self.called_ae_title}"


@dataclass
class TransferAttempt:
    """单次 C-STORE 发送尝试记录（只追加不覆盖，PRD FR-13）。"""

    sop_instance_uid: str
    target_host: str
    target_port: int
    calling_ae_title: str
    called_ae_title: str
    sop_class_uid: str
    transfer_syntax_uid: str = ""
    config_id: int | None = None
    started_at: str = field(default_factory=now_iso)
    finished_at: str | None = None
    result: TransferResult = TransferResult.SENDING
    dicom_status: str = ""   # 例如 "0x0000"、"0x0110"
    failure_stage: str = ""  # file_check / connect / association / presentation_context / c_store / response
    message: str = ""
    attempt_id: int | None = None


@dataclass
class AuditLog:
    """关键操作脱敏日志（PRD FR-14，不记录密码、密钥或完整患者敏感资料）。"""

    action: str
    target_type: str
    target_id: str
    result: str
    summary: str = ""
    created_at: str = field(default_factory=now_iso)
    log_id: int | None = None
