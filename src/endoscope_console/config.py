"""全局配置常量、默认参数与 ID/UID 生成工具。"""

from __future__ import annotations

import sys
import uuid
from datetime import datetime
from pathlib import Path


def _project_root() -> Path:
    """运行时数据的根目录。

    源码运行时是仓库根目录；PyInstaller 打包后 ``__file__`` 指向解压出的内部目录，
    数据不能写在那里，所以改用 exe 所在的文件夹（data/ 就在 exe 旁边，和源码版布局一致）。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


# 项目根目录与默认运行时目录
PROJECT_ROOT = _project_root()
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_DB_PATH = DEFAULT_DATA_DIR / "endoscope_console.db"
DEFAULT_DICOM_DIR = DEFAULT_DATA_DIR / "dicom"
DEFAULT_RAW_DIR = DEFAULT_DATA_DIR / "raw_cache"

# 已验证硬件信息（详见 HD-WebCam-使用说明与设备信息.md）
DEFAULT_CAMERA_NAME = "HD WebCam"
DEFAULT_CAMERA_VID = 0x04F2
DEFAULT_CAMERA_PID = 0xB63F
DEFAULT_FRAME_WIDTH = 392
DEFAULT_FRAME_HEIGHT = 392
DEFAULT_FRAME_FPS = 30

# 图像软件调参默认值（PRD 7.3）
BRIGHTNESS_MIN = -100
BRIGHTNESS_MAX = 100
BRIGHTNESS_DEFAULT = 0
BRIGHTNESS_STEP = 5

CONTRAST_MIN = -100
CONTRAST_MAX = 100
CONTRAST_DEFAULT = 0
CONTRAST_STEP = 5

# 时限与默认值
PREVIEW_TIMEOUT_SECONDS = 2.0
TRANSFER_TIMEOUT_SECONDS = 30.0
DEFAULT_CALLING_AE_TITLE = "ENDO_SCU"
DEFAULT_PACS_PORT = 11112

# DICOM 协议层成功标准文案（PRD FR-12）
PROTOCOL_SUCCESS_MESSAGE = (
    "协议层发送成功（对端已接受存储请求），不代表医院业务系统已完成归档"
)
PROTOCOL_WARNING_MESSAGE = (
    "协议层发送成功但带警告（对端已接受存储请求），请核查警告信息"
)

# UID 根（UUID 衍生 UID：2.25.<128位整数>）
DICOM_UUID_UID_ROOT = "2.25."


def generate_dicom_uid() -> str:
    """生成符合 DICOM PS3.5 的全局唯一 UID（2.25.<UUID整数>，最长 64 字符）。"""
    uid = f"{DICOM_UUID_UID_ROOT}{uuid.uuid4().int}"
    if len(uid) > 64:
        raise ValueError(f"生成的 DICOM UID 超过 64 字符限制: {len(uid)}")
    return uid


def format_patient_id(seq: int) -> str:
    """按 PRD 约定格式化患者 ID：P + 6 位递增序号，如 P000001。"""
    if seq < 1:
        raise ValueError("患者序号必须为正整数")
    return f"P{seq:06d}"


def format_exam_id(seq: int, dt: datetime | None = None) -> str:
    """按 PRD 约定格式化检查 ID：E + YYYYMMDD + - + 3 位序号，如 E20261202-001。"""
    if seq < 1:
        raise ValueError("检查序号必须为正整数")
    now = dt or datetime.now()
    return f"E{now.strftime('%Y%m%d')}-{seq:03d}"


def now_iso() -> str:
    """返回本地当前时间 ISO-8601 字符串（精确到秒）。"""
    return datetime.now().isoformat(timespec="seconds")
