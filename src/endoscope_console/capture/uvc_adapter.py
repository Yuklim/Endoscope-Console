"""真实 UVC 内窥镜设备适配器（OpenCV 后端；macOS 上改用 AVFoundation 取帧，PRD FR-04 / FR-05）。

与 :class:`MockDeviceAdapter` 遵守同一 :class:`DeviceAdapter` 接口，供
CaptureService / CaptureTab 无差别替换。关键约束（见 HD-WebCam 设备说明）：

- 按设备名称 ``HD WebCam``（结合 VID ``0x04F2`` / PID ``0xB63F``）动态匹配，
  绝不把固定索引 ``0`` 当作设备身份；
- 固定采用已验证模式 ``392x392 @ 30fps``（不默认请求 1280x720）；
- 明确区分失败原因：未发现设备 / 系统权限未授予 / 被其他程序占用 / 初始化失败。

OpenCV 依赖在本模块中延迟导入，只有真正访问真实设备时才需要；无硬件或未安装
OpenCV 时应改用 MockDeviceAdapter，或注入 fake 后端进行契约级单测。
"""

from __future__ import annotations

import re
import sys

from endoscope_console.capture.device_adapter import CapturedFrame, DeviceAdapter, DeviceInfo
from endoscope_console.config import (
    DEFAULT_CAMERA_NAME,
    DEFAULT_CAMERA_PID,
    DEFAULT_CAMERA_VID,
    DEFAULT_FRAME_FPS,
    DEFAULT_FRAME_HEIGHT,
    DEFAULT_FRAME_WIDTH,
)
from endoscope_console.models.enums import DeviceState

# OpenCV VideoCaptureProperties 中的稳定属性 ID（避免在注入 fake 后端时强依赖 cv2 常量）。
_CAP_PROP_FRAME_WIDTH = 3
_CAP_PROP_FRAME_HEIGHT = 4
_CAP_PROP_FPS = 5

# 默认枚举时最多探测的索引个数（跨平台 OpenCV 无法提供设备名，按索引探测是兜底手段）。
_DEFAULT_PROBE_INDEX_COUNT = 4


class UvcDeviceError(RuntimeError):
    """UVC 设备访问失败，携带可区分且可供界面明确提示的失败原因。"""

    REASON_NOT_FOUND = "not_found"
    REASON_PERMISSION = "permission"
    REASON_BUSY = "busy"
    REASON_INIT = "init"

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason
        super().__init__(message)


def match_target_device(
    devices: list[DeviceInfo],
    *,
    name: str = DEFAULT_CAMERA_NAME,
    vid: int = DEFAULT_CAMERA_VID,
    pid: int = DEFAULT_CAMERA_PID,
) -> DeviceInfo | None:
    """按设备名称（优先）与 VID/PID（兜底）动态匹配目标设备，与索引顺序无关。"""
    for device in devices:
        if device.name == name:
            return device
    for device in devices:
        if vid is not None and pid is not None and device.vid == vid and device.pid == pid:
            return device
    return None


# ---------- macOS：按 OpenCV 的同一规则枚举摄像头名称 ----------
#
# OpenCV（4.x，cap_avfoundation_mac.mm）在 macOS 上取
#   AVCaptureDevice.devicesWithMediaType(Video) + devicesWithMediaType(Muxed)
# 再按 uniqueID 排序，排序后的下标就是 cv2.VideoCapture(index) 的 index。
# 这里用 pyobjc 调用同一个 API、按同一规则排序，得到「名称 → OpenCV 下标」的准确对应。
# 不能用 system_profiler：它会多列出 iPhone 连续互通相机等 OpenCV 看不到的设备，下标会错位。

_MACOS_MODEL_ID_RE = re.compile(r"VendorID_(\d+)\s+ProductID_(\d+)")

AUTH_AUTHORIZED = "authorized"
AUTH_DENIED = "denied"
AUTH_RESTRICTED = "restricted"
AUTH_NOT_DETERMINED = "not_determined"
_AUTH_BY_CODE = {0: AUTH_NOT_DETERMINED, 1: AUTH_RESTRICTED, 2: AUTH_DENIED, 3: AUTH_AUTHORIZED}


def _load_avfoundation():
    """返回 pyobjc 的 AVFoundation 模块；非 macOS 或未安装 pyobjc 时返回 None。"""
    if sys.platform != "darwin":
        return None
    try:
        import AVFoundation  # type: ignore[import-not-found]
    except ImportError:
        return None
    return AVFoundation


def parse_macos_vid_pid(model_id: str) -> tuple[int | None, int | None]:
    """从 macOS 的 modelID（如 ``UVC Camera VendorID_1266 ProductID_46655``）解析 VID/PID。"""
    match = _MACOS_MODEL_ID_RE.search(model_id or "")
    if not match:
        return None, None
    return int(match.group(1)), int(match.group(2))


def _macos_devices_in_opencv_order(av) -> list:
    devices = list(av.AVCaptureDevice.devicesWithMediaType_(av.AVMediaTypeVideo) or [])
    devices += list(av.AVCaptureDevice.devicesWithMediaType_(av.AVMediaTypeMuxed) or [])
    devices.sort(key=lambda d: str(d.uniqueID()))
    return devices


def enumerate_macos_cameras(av=None) -> list[DeviceInfo] | None:
    """按 OpenCV 的下标顺序列出摄像头（带真实名称与 VID/PID）；无法使用 AVFoundation 时返回 None。"""
    av = av if av is not None else _load_avfoundation()
    if av is None:
        return None
    result: list[DeviceInfo] = []
    for index, dev in enumerate(_macos_devices_in_opencv_order(av)):
        vid, pid = parse_macos_vid_pid(str(dev.modelID() or ""))
        result.append(DeviceInfo(name=str(dev.localizedName()), device_index=index, vid=vid, pid=pid))
    return result


def macos_camera_authorization(av=None) -> str | None:
    """macOS 摄像头隐私权限状态；无法查询时返回 None。"""
    av = av if av is not None else _load_avfoundation()
    if av is None:
        return None
    code = int(av.AVCaptureDevice.authorizationStatusForMediaType_(av.AVMediaTypeVideo))
    return _AUTH_BY_CODE.get(code, AUTH_NOT_DETERMINED)


def request_macos_camera_access(av=None) -> None:
    """触发系统的摄像头授权弹窗（结果异步返回，技师点「允许」后需重新连接）。"""
    av = av if av is not None else _load_avfoundation()
    if av is not None:
        av.AVCaptureDevice.requestAccessForMediaType_completionHandler_(av.AVMediaTypeVideo, lambda granted: None)


def macos_device_in_use(device_index: int, av=None) -> bool:
    """该下标的摄像头是否正被其他程序（FaceTime、Photo Booth、会议软件等）占用。"""
    av = av if av is not None else _load_avfoundation()
    if av is None:
        return False
    devices = _macos_devices_in_opencv_order(av)
    if not 0 <= device_index < len(devices):
        return False
    return bool(devices[device_index].isInUseByAnotherApplication())


class UvcDeviceAdapter(DeviceAdapter):
    """通过 OpenCV VideoCapture 访问真实 UVC 内窥镜摄像头。

    可通过 ``device_enumerator`` / ``capture_factory`` 注入枚举与打开逻辑，便于在
    无硬件环境中做契约单测，或在平台层提供更精确的设备名枚举。
    """

    def __init__(
        self,
        *,
        width: int = DEFAULT_FRAME_WIDTH,
        height: int = DEFAULT_FRAME_HEIGHT,
        fps: int = DEFAULT_FRAME_FPS,
        backend: int | None = None,
        device_enumerator=None,
        capture_factory=None,
        avfoundation=None,
    ) -> None:
        self._width = width
        self._height = height
        self._fps = fps
        self._backend = backend
        self._device_enumerator = device_enumerator
        self._capture_factory = capture_factory
        # 可注入假的 AVFoundation 模块做单测；None 表示运行时自动加载（仅 macOS）
        self._av = avfoundation
        # 枚举结果是否带真实设备名；只有名称不可靠（按下标探测）时才允许"唯一设备即目标"的兜底
        self._names_reliable = device_enumerator is not None
        self._state = DeviceState.DISCONNECTED
        self._capture = None
        self._current_device: DeviceInfo | None = None

    @property
    def state(self) -> DeviceState:
        return self._state

    @staticmethod
    def _import_cv2():
        try:
            import cv2
        except ImportError as exc:  # pragma: no cover - 仅在真实设备路径触发
            raise UvcDeviceError(
                UvcDeviceError.REASON_INIT,
                "未安装 opencv-python，无法访问真实 UVC 设备；无硬件时请改用 MockDeviceAdapter",
            ) from exc
        return cv2

    def discover_devices(self) -> list[DeviceInfo]:
        """枚举可用视频设备。返回 DeviceInfo 列表（可能为空，表示未发现设备）。"""
        try:
            if self._device_enumerator is not None:
                devices = list(self._device_enumerator())
            else:
                devices = self._default_enumerate()
        except UvcDeviceError:
            raise
        except Exception as exc:
            raise UvcDeviceError(
                UvcDeviceError.REASON_INIT, f"设备枚举失败：{exc}"
            ) from exc
        return devices

    def _avfoundation(self):
        return self._av if self._av is not None else _load_avfoundation()

    def _default_enumerate(self) -> list[DeviceInfo]:
        """macOS 上按 OpenCV 的顺序取真实设备名；其他平台按索引探测。"""
        mac_devices = enumerate_macos_cameras(self._avfoundation())
        if mac_devices is not None:
            self._names_reliable = True
            return mac_devices
        self._names_reliable = False
        return self._probe_indices()

    def _probe_indices(self) -> list[DeviceInfo]:
        """兜底枚举：按索引探测可打开的摄像头。

        跨平台 OpenCV 不提供设备名，故默认枚举只能给出索引；真正的按名匹配依赖平台
        层枚举（注入 ``device_enumerator``）或显式传入 :class:`DeviceInfo`。
        """
        cv2 = self._import_cv2()
        devices: list[DeviceInfo] = []
        for index in range(_DEFAULT_PROBE_INDEX_COUNT):
            capture = None
            try:
                capture = self._open_capture(cv2, index)
                if capture is not None and capture.isOpened():
                    devices.append(
                        DeviceInfo(
                            name=f"UVC Camera {index}",
                            device_index=index,
                            width=self._width,
                            height=self._height,
                            fps=self._fps,
                        )
                    )
            finally:
                if capture is not None:
                    try:
                        capture.release()
                    except Exception:
                        pass
        return devices

    def _open_capture(self, cv2, device_index: int):
        backend = self._backend
        if backend is None and sys.platform == "darwin":
            av = self._avfoundation()
            if av is not None:
                # OpenCV 的 AVFoundation 后端固定设 PresetMedium，只支持 392x392 的内窥镜会被系统拒绝，
                # 打不开；macOS 上改用自带的 AVFoundation 取帧（下标规则相同），详见 macos_capture.py
                from endoscope_console.capture.macos_capture import AVFoundationCapture

                return AVFoundationCapture(device_index, av)
            # 名称→下标的对应关系是按 AVFoundation 后端的排序规则算的，必须用同一个后端打开
            backend = cv2.CAP_AVFOUNDATION
        if backend is None:
            return cv2.VideoCapture(device_index)
        return cv2.VideoCapture(device_index, backend)

    def connect(self, device: DeviceInfo | None = None) -> DeviceInfo:
        """发现并连接目标设备，进入 PREVIEWING；失败时抛出带原因的 UvcDeviceError。"""
        self._state = DeviceState.CONNECTING
        try:
            if self._capture_factory is None:
                self._check_macos_permission()
            if device is None:
                devices = self.discover_devices()
                device = match_target_device(devices)
                if device is None and len(devices) == 1 and not self._names_reliable:
                    # 拿不到设备名时只能假定唯一的摄像头就是内窥镜；拿得到名字时绝不拿别的摄像头顶替
                    device = devices[0]
                if device is None:
                    self._state = DeviceState.ERROR
                    found = "、".join(d.name for d in devices) or "无"
                    raise UvcDeviceError(
                        UvcDeviceError.REASON_NOT_FOUND,
                        f"未发现内窥镜设备（{DEFAULT_CAMERA_NAME}）。当前检测到的摄像头：{found}。"
                        "请检查 USB 连接后重新连接。",
                    )
            if getattr(device, "is_mock", False):
                self._state = DeviceState.ERROR
                raise UvcDeviceError(
                    UvcDeviceError.REASON_INIT,
                    "UvcDeviceAdapter 不接受 Mock 设备，请改用 MockDeviceAdapter",
                )

            if self._capture_factory is not None:
                capture = self._capture_factory(device)
            else:
                cv2 = self._import_cv2()
                capture = self._open_capture(cv2, device.device_index)

            if capture is None:
                self._state = DeviceState.ERROR
                raise UvcDeviceError(
                    UvcDeviceError.REASON_INIT,
                    "采集后端初始化失败（无法创建 VideoCapture）",
                )
            if not capture.isOpened():
                self._state = DeviceState.ERROR
                if self._capture_factory is None and macos_device_in_use(
                    device.device_index, self._avfoundation()
                ):
                    raise UvcDeviceError(
                        UvcDeviceError.REASON_BUSY,
                        f"{device.name} 正被其他程序占用（如 FaceTime、Photo Booth、会议软件），请关闭后重新连接",
                    )
                detail = getattr(capture, "open_error", None)
                raise UvcDeviceError(
                    UvcDeviceError.REASON_BUSY,
                    f"设备无法打开：{detail}" if detail
                    else "设备被占用或无法打开：请检查系统摄像头权限与是否被其他程序占用",
                )

            self._apply_video_mode(capture)
            self._capture = capture
            self._current_device = device
            self._state = DeviceState.PREVIEWING
            return device
        except UvcDeviceError:
            raise
        except Exception as exc:
            self._state = DeviceState.ERROR
            raise UvcDeviceError(
                UvcDeviceError.REASON_INIT, f"连接设备失败：{exc}"
            ) from exc

    def _check_macos_permission(self) -> None:
        """macOS 摄像头隐私权限：未授权时给出明确原因，而不是笼统的"无法打开"。"""
        status = macos_camera_authorization(self._avfoundation())
        if status in (None, AUTH_AUTHORIZED):
            return
        self._state = DeviceState.ERROR
        if status == AUTH_NOT_DETERMINED:
            request_macos_camera_access(self._avfoundation())
            raise UvcDeviceError(
                UvcDeviceError.REASON_PERMISSION,
                "已向系统申请摄像头权限：请在弹出的对话框中点「允许」，然后再点一次「连接设备」",
            )
        raise UvcDeviceError(
            UvcDeviceError.REASON_PERMISSION,
            "macOS 未允许本程序使用摄像头：请到「系统设置 → 隐私与安全性 → 摄像头」中，"
            "打开运行本程序的终端（如 终端 / iTerm / VS Code）的开关，然后退出并重新启动程序",
        )

    def _apply_video_mode(self, capture) -> None:
        """固定请求已验证模式 392x392@30fps（不默认 1280x720）。"""
        for prop, value in (
            (_CAP_PROP_FRAME_WIDTH, self._width),
            (_CAP_PROP_FRAME_HEIGHT, self._height),
            (_CAP_PROP_FPS, self._fps),
        ):
            try:
                capture.set(prop, value)
            except Exception:
                # 某些后端不支持设置，读取阶段再校验实际尺寸
                pass

    def read_frame(self) -> CapturedFrame:
        """读取一帧并转换为 RGB 8-bit 字节流；设备断开时上报明确错误。"""
        if self._state != DeviceState.PREVIEWING or self._capture is None:
            self._state = DeviceState.DISCONNECTED
            raise RuntimeError("设备未连接或已断开，无法获取有效预览帧")

        cv2 = self._import_cv2()
        ok, bgr = self._capture.read()
        if not ok or bgr is None:
            self._state = DeviceState.DISCONNECTED
            raise RuntimeError("设备断开或读取失败（可能被拔出或被其他程序占用）")

        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        height, width = rgb.shape[:2]
        frame = CapturedFrame(
            width=width,
            height=height,
            rgb_bytes=bytes(rgb.tobytes()),
        )
        frame.validate()
        return frame

    def disconnect(self) -> None:
        """释放摄像头句柄并回到 DISCONNECTED。"""
        if self._capture is not None:
            try:
                self._capture.release()
            except Exception:
                pass
        self._capture = None
        self._current_device = None
        self._state = DeviceState.DISCONNECTED
