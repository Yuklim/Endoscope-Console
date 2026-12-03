"""核心业务状态枚举（与 PRD 7.2 与 UML 类图保持一致）。"""

from __future__ import annotations

from enum import Enum


class ImageStatus(str, Enum):
    """图像生命周期状态。"""

    PENDING_CONFIRM = "PENDING_CONFIRM"   # 采集待确认（未落盘）
    DISCARDED = "DISCARDED"               # 技师放弃
    ENCODING = "ENCODING"                 # DICOM 编码中
    SAVE_FAILED = "SAVE_FAILED"           # 保存失败（不进入正式列表）
    SAVED = "SAVED"                       # 已本地保存（可发送）
    SENDING = "SENDING"                   # 正在发送
    SENT = "SENT"                         # 协议层发送成功（sent=1）
    SEND_FAILED = "SEND_FAILED"           # 发送失败（保留文件可重试）
    UNKNOWN = "UNKNOWN"                   # 状态待确认（不可显示为成功）
    FILE_MISSING = "FILE_MISSING"         # 本地文件缺失（禁止发送）


class TransferResult(str, Enum):
    """单次 C-STORE 传输尝试结果。"""

    SENDING = "SENDING"   # 发起中
    SUCCESS = "SUCCESS"   # 0x0000 协议层成功
    WARNING = "WARNING"   # 0xB000 成功但带警告
    FAILED = "FAILED"     # 失败（连接/协商/拒绝/异常）
    UNKNOWN = "UNKNOWN"   # 中断或超时后状态未知


class DeviceState(str, Enum):
    """内窥镜设备连接与预览状态。"""

    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    PREVIEWING = "PREVIEWING"
    PREVIEW_TIMEOUT = "PREVIEW_TIMEOUT"
    ERROR = "ERROR"


class SopClassProfile(str, Enum):
    """本项目声明支持的 DICOM SOP Class 档位。"""

    VL_ENDOSCOPIC = "VL_ENDOSCOPIC"         # 主用：VL Endoscopic Image Storage
    SECONDARY_CAPTURE = "SECONDARY_CAPTURE" # 兜底：Secondary Capture Image Storage
