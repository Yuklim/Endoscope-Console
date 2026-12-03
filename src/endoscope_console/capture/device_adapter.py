"""设备适配层接口与无硬件模拟适配器（PRD FR-04 / FR-05 / UML 2.2）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from endoscope_console.config import (
    DEFAULT_CAMERA_NAME,
    DEFAULT_CAMERA_PID,
    DEFAULT_CAMERA_VID,
    DEFAULT_FRAME_FPS,
    DEFAULT_FRAME_HEIGHT,
    DEFAULT_FRAME_WIDTH,
    now_iso,
)
from endoscope_console.models.enums import DeviceState


@dataclass(frozen=True)
class DeviceInfo:
    """枚举到的视频设备描述（分离物理身份与动态索引）。"""

    name: str
    device_index: int
    vid: int | None = None
    pid: int | None = None
    width: int = DEFAULT_FRAME_WIDTH
    height: int = DEFAULT_FRAME_HEIGHT
    fps: int = DEFAULT_FRAME_FPS
    is_mock: bool = False


@dataclass(frozen=True)
class CapturedFrame:
    """采集到的单帧 RGB 8-bit 图像数据（不强绑定 OpenCV/NumPy 便于契约单测）。"""

    width: int
    height: int
    rgb_bytes: bytes
    captured_at: str = field(default_factory=now_iso)

    def validate(self) -> None:
        expected = self.width * self.height * 3
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"无效帧尺寸: {self.width}x{self.height}")
        if len(self.rgb_bytes) != expected:
            raise ValueError(
                f"RGB 像素字节长度不匹配：期望 {expected}，实际 {len(self.rgb_bytes)}"
            )


class DeviceAdapter(ABC):
    """统一内窥镜采集接口：UvcDeviceAdapter 与 MockDeviceAdapter 共同遵守。"""

    @property
    @abstractmethod
    def state(self) -> DeviceState:
        ...

    @abstractmethod
    def discover_devices(self) -> list[DeviceInfo]:
        ...

    @abstractmethod
    def connect(self, device: DeviceInfo | None = None) -> DeviceInfo:
        ...

    @abstractmethod
    def read_frame(self) -> CapturedFrame:
        ...

    @abstractmethod
    def disconnect(self) -> None:
        ...


class MockDeviceAdapter(DeviceAdapter):
    """无摄像头环境下的模拟内窥镜适配器（输出 392x392 RGB 渐变测试图）。"""

    def __init__(
        self,
        *,
        width: int = DEFAULT_FRAME_WIDTH,
        height: int = DEFAULT_FRAME_HEIGHT,
        simulate_disconnect: bool = False,
    ) -> None:
        self._width = width
        self._height = height
        self._simulate_disconnect = simulate_disconnect
        self._state = DeviceState.DISCONNECTED
        self._frame_seq = 0
        self._device = DeviceInfo(
            name=f"{DEFAULT_CAMERA_NAME} (Mock)",
            device_index=-1,
            vid=DEFAULT_CAMERA_VID,
            pid=DEFAULT_CAMERA_PID,
            width=width,
            height=height,
            fps=DEFAULT_FRAME_FPS,
            is_mock=True,
        )

    @property
    def state(self) -> DeviceState:
        return self._state

    def set_simulate_disconnect(self, disconnected: bool) -> None:
        self._simulate_disconnect = disconnected
        if disconnected:
            self._state = DeviceState.DISCONNECTED

    def discover_devices(self) -> list[DeviceInfo]:
        return [] if self._simulate_disconnect else [self._device]

    def connect(self, device: DeviceInfo | None = None) -> DeviceInfo:
        if self._simulate_disconnect:
            self._state = DeviceState.ERROR
            raise RuntimeError("未发现模拟内窥镜设备（simulate_disconnect=True）")
        self._state = DeviceState.PREVIEWING
        return self._device

    def read_frame(self) -> CapturedFrame:
        if self._simulate_disconnect or self._state != DeviceState.PREVIEWING:
            self._state = DeviceState.DISCONNECTED
            raise RuntimeError("设备未连接或已断开，无法获取有效预览帧")
        self._frame_seq += 1
        # 生成带圆形内镜视野感的 8-bit RGB 字节流（纯标准库即可运行）
        buf = bytearray(self._width * self._height * 3)
        cx, cy = self._width // 2, self._height // 2
        r2 = (min(cx, cy) - 8) ** 2
        shift = (self._frame_seq * 7) % 60
        idx = 0
        for y in range(self._height):
            dy2 = (y - cy) ** 2
            for x in range(self._width):
                if (x - cx) ** 2 + dy2 <= r2:
                    buf[idx] = min(255, 160 + shift)
                    buf[idx + 1] = (x * 255) // max(1, self._width - 1)
                    buf[idx + 2] = (y * 255) // max(1, self._height - 1)
                else:
                    buf[idx] = 12
                    buf[idx + 1] = 12
                    buf[idx + 2] = 12
                idx += 3
        frame = CapturedFrame(
            width=self._width, height=self._height, rgb_bytes=bytes(buf)
        )
        frame.validate()
        return frame

    def disconnect(self) -> None:
        self._state = DeviceState.DISCONNECTED
