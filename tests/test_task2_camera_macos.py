"""真机联调准备：macOS 摄像头名称→OpenCV 下标映射、权限与占用提示、自检工具（用假 AVFoundation，无需硬件）。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

from endoscope_console.capture.device_adapter import DeviceInfo
from endoscope_console.capture.uvc_adapter import (
    AUTH_AUTHORIZED,
    UvcDeviceAdapter,
    UvcDeviceError,
    enumerate_macos_cameras,
    macos_device_in_use,
    parse_macos_vid_pid,
)
from endoscope_console.config import DEFAULT_CAMERA_NAME

_TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))


class _FakeDevice:
    def __init__(self, name: str, unique_id: str, model_id: str, in_use: bool = False) -> None:
        self._name, self._uid, self._model, self._in_use = name, unique_id, model_id, in_use

    def localizedName(self) -> str:  # noqa: N802 (Objective-C 命名)
        return self._name

    def uniqueID(self) -> str:  # noqa: N802
        return self._uid

    def modelID(self) -> str:  # noqa: N802
        return self._model

    def isInUseByAnotherApplication(self) -> bool:  # noqa: N802
        return self._in_use


class _FakeAV:
    """模拟 pyobjc 的 AVFoundation 模块。"""

    AVMediaTypeVideo = "vide"
    AVMediaTypeMuxed = "muxx"

    def __init__(self, video: list[_FakeDevice], muxed: list[_FakeDevice] | None = None, auth: int = 3) -> None:
        av = self
        self.access_requested = 0

        class AVCaptureDevice:
            @staticmethod
            def devicesWithMediaType_(media_type):  # noqa: N802
                return video if media_type == av.AVMediaTypeVideo else (muxed or [])

            @staticmethod
            def authorizationStatusForMediaType_(media_type):  # noqa: N802
                return auth

            @staticmethod
            def requestAccessForMediaType_completionHandler_(media_type, handler):  # noqa: N802
                av.access_requested += 1

        self.AVCaptureDevice = AVCaptureDevice


class _FakeCapture:
    def __init__(self, opened: bool = True, frames: int = 10_000) -> None:
        self._opened, self._left = opened, frames

    def isOpened(self) -> bool:  # noqa: N802
        return self._opened

    def set(self, *args) -> bool:
        return True

    def release(self) -> None:
        pass

    def read(self):
        if self._left <= 0:
            return False, None
        self._left -= 1
        return True, np.full((392, 392, 3), 90, dtype=np.uint8)


# 本机实测场景：MacBook 内置相机 + HD WebCam；uniqueID 排序决定 OpenCV 下标
_BUILTIN = _FakeDevice("MacBook Air的相机", "6C707041-05AC-0010-000C-000000000001", "MacBook Air的相机")
_ENDOSCOPE = _FakeDevice(DEFAULT_CAMERA_NAME, "0x1420000004f2b63f", "UVC Camera VendorID_1266 ProductID_46655")


class MacCameraMappingTestCase(unittest.TestCase):
    def test_parse_vid_pid_from_model_id(self) -> None:
        self.assertEqual(parse_macos_vid_pid("UVC Camera VendorID_1266 ProductID_46655"), (1266, 46655))
        self.assertEqual(parse_macos_vid_pid("MacBook Air的相机"), (None, None))

    def test_enumeration_uses_opencv_order_sorted_by_unique_id(self) -> None:
        # AVFoundation 返回顺序是内置相机在前，OpenCV 排序后内窥镜是下标 0
        av = _FakeAV([_BUILTIN, _ENDOSCOPE])
        devices = enumerate_macos_cameras(av)
        assert devices is not None
        self.assertEqual([(d.device_index, d.name) for d in devices], [(0, DEFAULT_CAMERA_NAME), (1, "MacBook Air的相机")])
        self.assertEqual((devices[0].vid, devices[0].pid), (1266, 46655))

    def test_muxed_devices_are_included_like_opencv(self) -> None:
        muxed = _FakeDevice("DV Cam", "0000-muxed", "x")
        devices = enumerate_macos_cameras(_FakeAV([_BUILTIN], muxed=[muxed]))
        assert devices is not None
        self.assertEqual([d.name for d in devices], ["DV Cam", "MacBook Air的相机"])

    def test_connect_picks_endoscope_by_name_and_reports_index(self) -> None:
        opened: list[int] = []
        adapter = UvcDeviceAdapter(
            avfoundation=_FakeAV([_BUILTIN, _ENDOSCOPE]),
            capture_factory=lambda d: opened.append(d.device_index) or _FakeCapture(),
        )
        device = adapter.connect()
        self.assertEqual(device.name, DEFAULT_CAMERA_NAME)
        self.assertEqual(opened, [0])
        self.assertEqual(adapter.read_frame().width, 392)

    def test_only_builtin_camera_is_never_used_as_endoscope(self) -> None:
        adapter = UvcDeviceAdapter(
            avfoundation=_FakeAV([_BUILTIN]),
            capture_factory=lambda d: self.fail("不应打开内置相机"),
        )
        with self.assertRaises(UvcDeviceError) as cm:
            adapter.connect()
        self.assertEqual(cm.exception.reason, UvcDeviceError.REASON_NOT_FOUND)
        self.assertIn("MacBook Air的相机", str(cm.exception))

    def test_permission_denied_and_not_determined(self) -> None:
        denied = UvcDeviceAdapter(avfoundation=_FakeAV([_ENDOSCOPE], auth=2))
        with self.assertRaises(UvcDeviceError) as cm:
            denied.connect()
        self.assertEqual(cm.exception.reason, UvcDeviceError.REASON_PERMISSION)
        self.assertIn("隐私与安全性", str(cm.exception))

        av = _FakeAV([_ENDOSCOPE], auth=0)
        undecided = UvcDeviceAdapter(avfoundation=av)
        with self.assertRaises(UvcDeviceError) as cm:
            undecided.connect()
        self.assertEqual(cm.exception.reason, UvcDeviceError.REASON_PERMISSION)
        self.assertEqual(av.access_requested, 1)

    def test_busy_device_reported_as_in_use(self) -> None:
        busy = _FakeDevice(DEFAULT_CAMERA_NAME, "0x1", "UVC Camera VendorID_1266 ProductID_46655", in_use=True)
        av = _FakeAV([busy])
        self.assertTrue(macos_device_in_use(0, av))
        adapter = UvcDeviceAdapter(avfoundation=av)
        # 不注入 capture_factory 才走真实打开路径；这里让 cv2 打开一个不存在的下标来模拟"打不开"
        adapter._open_capture = lambda cv2, index: _FakeCapture(opened=False)  # type: ignore[method-assign]
        with self.assertRaises(UvcDeviceError) as cm:
            adapter.connect()
        self.assertEqual(cm.exception.reason, UvcDeviceError.REASON_BUSY)
        self.assertIn("其他程序占用", str(cm.exception))

    def test_authorized_constant(self) -> None:
        self.assertEqual(AUTH_AUTHORIZED, "authorized")


class CameraCheckToolTestCase(unittest.TestCase):
    def test_stream_test_reports_fps_and_saves_snapshot(self) -> None:
        import camera_check

        original = camera_check.UvcDeviceAdapter
        camera_check.UvcDeviceAdapter = lambda: original(  # type: ignore[assignment]
            device_enumerator=lambda: [], capture_factory=lambda d: _FakeCapture(frames=10**9)
        )
        try:
            with tempfile.TemporaryDirectory() as tmp:
                ok = camera_check.stream_test(DeviceInfo(name=DEFAULT_CAMERA_NAME, device_index=0), 0.3, Path(tmp))
                self.assertTrue(ok)
                self.assertEqual(len(list(Path(tmp).glob("snapshot_*.png"))), 1)
        finally:
            camera_check.UvcDeviceAdapter = original  # type: ignore[assignment]


if __name__ == "__main__":
    unittest.main()
