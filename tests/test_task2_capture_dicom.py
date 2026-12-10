"""任务二自动化测试：UvcDeviceAdapter、CaptureService 与 CaptureTab（PRD FR-04 ~ FR-09）。"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from endoscope_console.app import configure_qt_plugin_path, create_app_context

configure_qt_plugin_path()

from PyQt5.QtWidgets import QApplication

from endoscope_console.capture.device_adapter import (
    CapturedFrame,
    DeviceAdapter,
    DeviceInfo,
    MockDeviceAdapter,
)
from endoscope_console.capture.image_processing import adjust_brightness_contrast_bytes
from endoscope_console.capture.uvc_adapter import (
    UvcDeviceAdapter,
    UvcDeviceError,
    match_target_device,
)
from endoscope_console.config import (
    BRIGHTNESS_DEFAULT,
    BRIGHTNESS_MAX,
    BRIGHTNESS_MIN,
    BRIGHTNESS_STEP,
    CONTRAST_DEFAULT,
    CONTRAST_MAX,
    CONTRAST_MIN,
    CONTRAST_STEP,
    DEFAULT_CAMERA_NAME,
    DEFAULT_CAMERA_PID,
    DEFAULT_CAMERA_VID,
    PREVIEW_TIMEOUT_SECONDS,
)
from endoscope_console.models.enums import DeviceState, ImageStatus
from endoscope_console.services.capture_service import CaptureService
from endoscope_console.state.session import ExamSession
from endoscope_console.ui.capture_tab import CaptureTab


class _StaticAdapter(DeviceAdapter):
    """返回恒定帧的极简适配器，用于精确断言亮度/对比度应用结果。"""

    def __init__(self, rgb_bytes: bytes, width: int = 4, height: int = 4) -> None:
        self._frame = CapturedFrame(width=width, height=height, rgb_bytes=rgb_bytes)
        self._state = DeviceState.PREVIEWING

    @property
    def state(self) -> DeviceState:
        return self._state

    def discover_devices(self) -> list[DeviceInfo]:
        return []

    def connect(self, device: DeviceInfo | None = None) -> DeviceInfo:
        self._state = DeviceState.PREVIEWING
        return DeviceInfo(name="static", device_index=0)

    def read_frame(self) -> CapturedFrame:
        return self._frame

    def disconnect(self) -> None:
        self._state = DeviceState.DISCONNECTED


class _FakeCapture:
    """模拟 cv2.VideoCapture 的最小对象，供 UvcDeviceAdapter 注入使用。"""

    def __init__(self, bgr=None, opened: bool = True) -> None:
        self._bgr = bgr
        self._opened = opened
        self._consumed = False

    def isOpened(self) -> bool:
        return self._opened

    def set(self, *args) -> bool:
        return True

    def get(self, *args):
        return 0.0

    def release(self) -> None:
        pass

    def read(self):
        if self._consumed:
            return (False, None)
        self._consumed = True
        return (True, self._bgr)


class UvcDeviceAdapterTestCase(unittest.TestCase):
    def test_uvc_adapter_is_a_device_adapter(self) -> None:
        self.assertTrue(issubclass(UvcDeviceAdapter, DeviceAdapter))
        adapter = UvcDeviceAdapter()
        for method in ("discover_devices", "connect", "read_frame", "disconnect"):
            self.assertTrue(callable(getattr(adapter, method)))
        self.assertEqual(adapter.state, DeviceState.DISCONNECTED)

    def test_match_target_device_prefers_name_over_index(self) -> None:
        devices = [
            DeviceInfo(name="Integrated Webcam", device_index=0),
            DeviceInfo(
                name=DEFAULT_CAMERA_NAME,
                device_index=3,
                vid=DEFAULT_CAMERA_VID,
                pid=DEFAULT_CAMERA_PID,
            ),
        ]
        self.assertEqual(match_target_device(devices).device_index, 3)

    def test_match_target_device_falls_back_to_vid_pid(self) -> None:
        devices = [
            DeviceInfo(
                name="Unknown Cam",
                device_index=2,
                vid=DEFAULT_CAMERA_VID,
                pid=DEFAULT_CAMERA_PID,
            ),
        ]
        self.assertEqual(match_target_device(devices).device_index, 2)

    def test_match_target_device_returns_none_when_absent(self) -> None:
        self.assertIsNone(match_target_device([DeviceInfo(name="Other", device_index=0)]))

    def test_discover_devices_uses_injected_enumerator(self) -> None:
        expected = [DeviceInfo(name=DEFAULT_CAMERA_NAME, device_index=5, vid=DEFAULT_CAMERA_VID, pid=DEFAULT_CAMERA_PID)]
        adapter = UvcDeviceAdapter(device_enumerator=lambda: expected)
        self.assertEqual(adapter.discover_devices(), expected)

    def test_connect_reports_not_found_without_devices(self) -> None:
        adapter = UvcDeviceAdapter(device_enumerator=lambda: [])
        with self.assertRaises(UvcDeviceError) as cm:
            adapter.connect()
        self.assertEqual(cm.exception.reason, UvcDeviceError.REASON_NOT_FOUND)
        self.assertEqual(adapter.state, DeviceState.ERROR)

    def test_connect_reports_busy_when_device_cannot_open(self) -> None:
        adapter = UvcDeviceAdapter(
            device_enumerator=lambda: [DeviceInfo(name=DEFAULT_CAMERA_NAME, device_index=0)],
            capture_factory=lambda d: _FakeCapture(None, opened=False),
        )
        with self.assertRaises(UvcDeviceError) as cm:
            adapter.connect()
        self.assertEqual(cm.exception.reason, UvcDeviceError.REASON_BUSY)
        self.assertEqual(adapter.state, DeviceState.ERROR)

    def test_connect_reports_init_when_backend_fails(self) -> None:
        adapter = UvcDeviceAdapter(
            device_enumerator=lambda: [DeviceInfo(name=DEFAULT_CAMERA_NAME, device_index=0)],
            capture_factory=lambda d: None,
        )
        with self.assertRaises(UvcDeviceError) as cm:
            adapter.connect()
        self.assertEqual(cm.exception.reason, UvcDeviceError.REASON_INIT)

    def test_read_frame_converts_bgr_to_rgb_and_disconnect(self) -> None:
        import numpy as np

        bgr = np.zeros((6, 8, 3), dtype=np.uint8)
        bgr[0, 0] = (255, 0, 0)  # BGR -> RGB (0, 0, 255)
        adapter = UvcDeviceAdapter(
            device_enumerator=lambda: [
                DeviceInfo(name=DEFAULT_CAMERA_NAME, device_index=3, vid=DEFAULT_CAMERA_VID, pid=DEFAULT_CAMERA_PID)
            ],
            capture_factory=lambda d: _FakeCapture(bgr),
        )
        device = adapter.connect()
        self.assertEqual(device.device_index, 3)  # 靠名称匹配而非固定索引 0

        frame = adapter.read_frame()
        self.assertEqual((frame.width, frame.height), (8, 6))
        self.assertEqual(frame.rgb_bytes[:3], b"\x00\x00\xff")

        adapter.disconnect()
        self.assertEqual(adapter.state, DeviceState.DISCONNECTED)
        with self.assertRaises(RuntimeError):
            adapter.read_frame()


class CaptureServiceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        root = Path(self.tmpdir.name)
        self.ctx = create_app_context(db_path=root / "t.db", dicom_dir=root / "dicom")
        self.service = CaptureService(
            session=self.ctx.session,
            images=self.ctx.images,
            storage=self.ctx.local_storage,
            audits=self.ctx.audits,
            raw_dir=root / "raw",
        )
        svc = self.ctx.patient_exam_service
        p = svc.create_patient(name="采集测试", sex="M", birth_date="1990-01-01")
        svc.create_exam_and_activate(
            patient_id=p.patient_id, exam_type="电子胃镜", body_part="STOMACH", operator_name="技师甲"
        )
        svc.confirm_current_context()

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_capture_blocks_unconfirmed_context(self) -> None:
        fresh = CaptureService(
            session=ExamSession(),
            images=self.ctx.images,
            storage=self.ctx.local_storage,
            audits=self.ctx.audits,
            raw_dir=Path(self.tmpdir.name) / "raw2",
        )
        adapter = MockDeviceAdapter()
        adapter.connect()
        with self.assertRaises(RuntimeError):
            fresh.capture(adapter)

    def test_capture_applies_brightness_contrast(self) -> None:
        rgb = bytes(range(48))  # 4*4*3
        adapter = _StaticAdapter(rgb, width=4, height=4)
        pending = self.service.capture(adapter, brightness=20, contrast=10)
        self.assertEqual(pending.brightness, 20)
        self.assertEqual(pending.contrast, 10)
        self.assertEqual(
            pending.frame.rgb_bytes, adjust_brightness_contrast_bytes(rgb, 20, 10)
        )

    def test_confirm_writes_dicom_and_index_with_sent_zero(self) -> None:
        adapter = MockDeviceAdapter(width=32, height=32)
        adapter.connect()
        pending = self.service.capture(adapter, brightness=10, contrast=-5)
        image = self.service.confirm_capture(pending)

        self.assertFalse(image.sent)
        self.assertEqual(image.status, ImageStatus.SAVED)
        self.assertEqual(image.brightness, 10)
        self.assertEqual(image.contrast, -5)

        # 原子落盘 + 保留处理后原图
        self.assertTrue(self.ctx.local_storage.verify_readable(image.file_path))
        self.assertIsNotNone(image.raw_image_path)
        self.assertTrue(Path(image.raw_image_path).is_file())

        # SQLite 索引初始 sent=0
        db_img = self.ctx.images.get(image.sop_instance_uid)
        self.assertIsNotNone(db_img)
        self.assertFalse(db_img.sent)
        self.assertEqual(db_img.status, ImageStatus.SAVED)

        # pydicom 读回核对关键元数据与像素完全一致
        import pydicom

        ds = pydicom.dcmread(image.file_path)
        self.assertEqual(str(ds.Modality), "ES")
        self.assertEqual(str(ds.PatientID), image.patient_id)
        self.assertEqual(str(ds.StudyInstanceUID), self.ctx.session.current_exam.study_instance_uid)
        self.assertEqual(str(ds.SOPInstanceUID), image.sop_instance_uid)
        self.assertEqual(ds.PixelData, pending.frame.rgb_bytes)

        # 同检查内 InstanceNumber 递增
        pending2 = self.service.capture(adapter)
        image2 = self.service.confirm_capture(pending2)
        self.assertEqual(image2.instance_number, image.instance_number + 1)

    def test_discard_writes_no_index_but_audit(self) -> None:
        adapter = MockDeviceAdapter()
        adapter.connect()
        pending = self.service.capture(adapter)
        exam_id = self.ctx.session.current_exam.exam_id
        self.service.discard_capture(pending)

        self.assertEqual(len(self.ctx.images.list_by_exam(exam_id)), 0)
        logs = self.ctx.audits.list_recent(10)
        self.assertTrue(any(item.action == "IMAGE_DISCARD" for item in logs))

    def test_confirm_after_context_switch_raises(self) -> None:
        adapter = MockDeviceAdapter()
        adapter.connect()
        pending = self.service.capture(adapter)

        svc = self.ctx.patient_exam_service
        p2 = svc.create_patient(name="另一患者")
        svc.create_exam_and_activate(patient_id=p2.patient_id)

        with self.assertRaises(RuntimeError):
            self.service.confirm_capture(pending)

    def test_capture_service_accepts_uvc_adapter(self) -> None:
        import numpy as np

        bgr = np.zeros((8, 8, 3), dtype=np.uint8)
        adapter = UvcDeviceAdapter(
            device_enumerator=lambda: [
                DeviceInfo(name=DEFAULT_CAMERA_NAME, device_index=1, vid=DEFAULT_CAMERA_VID, pid=DEFAULT_CAMERA_PID)
            ],
            capture_factory=lambda d: _FakeCapture(bgr),
        )
        adapter.connect()
        pending = self.service.capture(adapter)
        image = self.service.confirm_capture(pending)
        self.assertFalse(image.sent)
        self.assertTrue(self.ctx.local_storage.verify_readable(image.file_path))


class CaptureTabTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        root = Path(self.tmpdir.name)
        self.ctx = create_app_context(db_path=root / "t.db", dicom_dir=root / "dicom")
        self.service = CaptureService(
            session=self.ctx.session,
            images=self.ctx.images,
            storage=self.ctx.local_storage,
            audits=self.ctx.audits,
            raw_dir=root / "raw",
        )
        svc = self.ctx.patient_exam_service
        p = svc.create_patient(name="界面采集", sex="F")
        svc.create_exam_and_activate(patient_id=p.patient_id, exam_type="电子胃镜")
        svc.confirm_current_context()
        self.tab = CaptureTab(self.service, self.ctx.session)

    def tearDown(self) -> None:
        self.tab.shutdown()
        self.tab.close()
        self.tab.deleteLater()
        self.tmpdir.cleanup()

    def _connect_mock_and_feed_frame(self) -> None:
        self.tab.device_combo.setCurrentIndex(self.tab.device_combo.findData("mock"))
        self.tab.connect_btn.click()
        self.assertIsNotNone(self.tab._adapter)
        # 停掉后台线程改为手动喂帧，避免无头环境线程噪声
        self.tab._stop_worker()
        frame = self.tab._adapter.read_frame()
        self.tab._on_frame_ready(frame)

    def test_sliders_defaults_and_reset(self) -> None:
        self.assertEqual(self.tab.brightness_slider.value(), BRIGHTNESS_DEFAULT)
        self.assertEqual(self.tab.contrast_slider.value(), CONTRAST_DEFAULT)
        self.assertEqual(self.tab.brightness_slider.minimum(), BRIGHTNESS_MIN)
        self.assertEqual(self.tab.brightness_slider.maximum(), BRIGHTNESS_MAX)
        self.assertEqual(self.tab.brightness_slider.singleStep(), BRIGHTNESS_STEP)
        self.assertEqual(self.tab.contrast_slider.singleStep(), CONTRAST_STEP)

        # 连接并喂帧后调参控件才可用，恢复默认方生效
        self._connect_mock_and_feed_frame()
        self.assertTrue(self.tab.reset_params_btn.isEnabled())

        self.tab.brightness_slider.setValue(35)
        self.tab.contrast_slider.setValue(-20)
        self.tab.reset_params_btn.click()
        self.assertEqual(self.tab.brightness_slider.value(), BRIGHTNESS_DEFAULT)
        self.assertEqual(self.tab.contrast_slider.value(), CONTRAST_DEFAULT)

    def test_mock_connect_and_capture_confirm_emits_image_saved(self) -> None:
        self._connect_mock_and_feed_frame()
        self.assertTrue(self.tab.capture_btn.isEnabled())

        saved: list[str] = []
        self.tab.image_saved.connect(saved.append)
        self.tab._prompt_confirm = lambda pending, b, c: True
        self.tab.capture_btn.click()

        self.assertEqual(len(saved), 1)
        sop_uid = saved[0]
        db_img = self.ctx.images.get(sop_uid)
        self.assertIsNotNone(db_img)
        self.assertFalse(db_img.sent)
        self.assertTrue(self.ctx.local_storage.verify_readable(db_img.file_path))

    def test_capture_discard_no_record(self) -> None:
        self._connect_mock_and_feed_frame()
        exam_id = self.ctx.session.current_exam.exam_id
        before = len(self.ctx.images.list_by_exam(exam_id))

        self.tab._prompt_confirm = lambda pending, b, c: False
        self.tab.capture_btn.click()

        self.assertEqual(len(self.ctx.images.list_by_exam(exam_id)), before)
        logs = self.ctx.audits.list_recent(10)
        self.assertTrue(any(item.action == "IMAGE_DISCARD" for item in logs))

    def test_capture_disabled_when_context_unconfirmed(self) -> None:
        self._connect_mock_and_feed_frame()
        self.assertTrue(self.tab.capture_btn.isEnabled())

        self.ctx.session.clear()
        self.assertFalse(self.tab.capture_btn.isEnabled())

    def test_preview_timeout_disables_capture(self) -> None:
        self._connect_mock_and_feed_frame()
        self.assertTrue(self.tab.capture_btn.isEnabled())

        # 人为把最后帧时间戳改到超时窗口之外，触发 2 秒无新帧检测
        self.tab._last_frame_at = time.monotonic() - PREVIEW_TIMEOUT_SECONDS - 1.0
        self.tab._check_preview_timeout()

        self.assertFalse(self.tab.capture_btn.isEnabled())
        self.assertIn("超时", self.tab.status_label.text())
        # 冻结画面被撤下并明确标记；设备已释放，可直接重新连接
        self.assertIsNone(self.tab.preview_label.pixmap())
        self.assertIn("无视频信号", self.tab.preview_label.text())
        self.assertIsNone(self.tab._adapter)
        self.assertTrue(self.tab.connect_btn.isEnabled())


if __name__ == "__main__":
    unittest.main()
