"""内窥镜设备适配与软件图像处理契约（任务二接入层）。"""

from .device_adapter import CapturedFrame, DeviceAdapter, DeviceInfo, MockDeviceAdapter
from .image_processing import adjust_brightness_contrast_bytes, validate_adjustment_params

__all__ = [
    "CapturedFrame",
    "DeviceAdapter",
    "DeviceInfo",
    "MockDeviceAdapter",
    "adjust_brightness_contrast_bytes",
    "validate_adjustment_params",
]
