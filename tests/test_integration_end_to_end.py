"""主干总装端到端测试（成员 B）：任务一建档 → 任务二采集存图 → 索引页可见 → 任务三发送到模拟 PACS。

按 app.main() 的方式组装 MainWindow + 真实 CaptureTab / TransferTab，验证三个模块之间的信号与数据衔接。
"""

from __future__ import annotations

import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from endoscope_console.app import configure_qt_plugin_path, create_app_context

configure_qt_plugin_path()

import pydicom
from PyQt5.QtCore import QEvent, QTimer
from PyQt5.QtWidgets import QApplication, QCheckBox, QSpinBox
from PyQt5.QtTest import QTest

from endoscope_console.dicom.contract import SECONDARY_CAPTURE_IMAGE_STORAGE
from endoscope_console.ui.capture_tab import CaptureTab
from endoscope_console.ui.main_window import MainWindow
from endoscope_console.ui.transfer_tab import TransferTab

_TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from mock_pacs_scp import start_mock_pacs  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class EndToEndIntegrationTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.ctx = create_app_context(db_path=self.root / "e2e.db", dicom_dir=self.root / "dicom")
        self.window = MainWindow(
            self.ctx.patient_exam_service,
            image_index_service=self.ctx.image_index_service,
            startup_report=self.ctx.startup_report,
        )
        self.capture_tab = CaptureTab(self.ctx.capture_service, self.ctx.session)
        self.transfer_tab = TransferTab(self.ctx.transfer_service, self.ctx.session)
        self.window.attach_capture_tab(self.capture_tab)
        self.window.attach_transfer_tab(self.transfer_tab)
        self.servers: list[object] = []

    def tearDown(self) -> None:
        self.transfer_tab.wait_for_idle()
        self.window.close()
        for server in self.servers:
            server.shutdown()  # type: ignore[attr-defined]
        self.tmpdir.cleanup()

    def _start_pacs(self, mode: str) -> tuple[int, Path]:
        port = _free_port()
        out = self.root / f"pacs_{mode}"
        self.servers.append(
            start_mock_pacs(host="127.0.0.1", port=port, ae_title="MOCK_PACS", out_dir=out, mode=mode, block=False)
        )
        return port, out

    def _capture_one(self, brightness: int = 0) -> str:
        """用 Mock 设备在采集页拍一张并确认保存，返回 SOP Instance UID。"""
        tab = self.capture_tab
        if tab._adapter is None:
            tab.device_combo.setCurrentIndex(tab.device_combo.findData("mock"))
            tab.connect_btn.click()
            tab._stop_worker()  # 无头测试里改为手动喂帧
        tab._on_frame_ready(tab._adapter.read_frame())
        tab.brightness_slider.setValue(brightness)
        saved: list[str] = []
        tab.image_saved.connect(saved.append)
        tab._prompt_confirm = lambda pending, b, c: True
        tab.capture_btn.click()
        tab.image_saved.disconnect(saved.append)
        self.assertEqual(len(saved), 1, tab.feedback_label.text())
        return saved[0]

    def _configure_receiver(self, port: int) -> None:
        tab = self.transfer_tab
        tab.host_input.setText("127.0.0.1")
        tab.port_input.setText(str(port))
        tab.called_ae_input.setText("MOCK_PACS")
        tab.save_config_btn.click()

    def test_uid_hierarchy_across_captures_and_exams(self) -> None:
        svc = self.ctx.patient_exam_service
        patient = svc.create_patient(name="模拟患者")
        def capture():
            uid = self._capture_one()
            ds = pydicom.dcmread(self.ctx.images.get(uid).file_path)
            self.assertEqual(ds.SOPInstanceUID, uid)
            self.assertEqual(ds.file_meta.MediaStorageSOPInstanceUID, uid)
            self.assertEqual(ds.file_meta.MediaStorageSOPClassUID, ds.SOPClassUID)
            return ds

        svc.create_exam_and_activate(patient_id=patient.patient_id)
        svc.confirm_current_context()
        first, second = capture(), capture()
        self.assertEqual(first.StudyInstanceUID, second.StudyInstanceUID)
        self.assertEqual(first.SeriesInstanceUID, second.SeriesInstanceUID)
        self.assertEqual(first.SOPClassUID, second.SOPClassUID)
        self.assertNotEqual(first.SOPInstanceUID, second.SOPInstanceUID)
        svc.create_exam_and_activate(patient_id=patient.patient_id)
        svc.confirm_current_context()
        third = capture()
        self.assertNotEqual(first.StudyInstanceUID, third.StudyInstanceUID)
        self.assertNotEqual(first.SeriesInstanceUID, third.SeriesInstanceUID)

    def test_scheduled_send_from_capture_page_to_mock_pacs(self):
        svc = self.ctx.patient_exam_service
        patient = svc.create_patient(name="定时测试")
        exam = svc.create_exam_and_activate(patient_id=patient.patient_id)
        svc.confirm_current_context()
        port, out = self._start_pacs("vl_and_sc")
        self._configure_receiver(port)
        tab = self.transfer_tab

        def enable():
            dialog = QApplication.activeModalWidget()
            dialog.findChild(QCheckBox).setChecked(True)
            dialog.findChild(QSpinBox).setValue(5)
            dialog.accept()

        QTimer.singleShot(0, enable)
        tab.schedule_btn.click()
        self.assertEqual(tab.schedule_timer.interval(), 5000)
        self.window.tabs.setCurrentWidget(self.capture_tab)
        uid = self._capture_one()
        self.ctx.session.clear()
        self.assertEqual(tab.image_table.rowCount(), 0)
        # 缩短测试等待，实际触发 Qt 定时器和后台网络线程。
        tab.schedule_timer.start(50)
        QTest.qWait(120)
        tab.schedule_timer.stop()
        tab.wait_for_idle()
        self.assertTrue(self.ctx.images.get(uid).sent)
        self.assertEqual(len(tab._service.list_attempts(uid)), 1)
        self.assertIs(self.window.tabs.currentWidget(), self.capture_tab)
        self.assertIn("1 成功", self.window.pacs_status.text())
        received = out / patient.patient_id / exam.study_instance_uid / f"{uid}.dcm"
        self.assertEqual(str(pydicom.dcmread(received).SOPInstanceUID), uid)

    def test_register_capture_index_and_send(self) -> None:
        svc = self.ctx.patient_exam_service
        patient = svc.create_patient(name="全链路患者", sex="M", birth_date="19850506")
        exam = svc.create_exam_and_activate(patient_id=patient.patient_id, exam_type="电子胃镜", body_part="STOMACH")

        # 未确认上下文：采集被锁定
        self.capture_tab.device_combo.setCurrentIndex(self.capture_tab.device_combo.findData("mock"))
        self.capture_tab.connect_btn.click()
        self.capture_tab._stop_worker()
        self.capture_tab._on_frame_ready(self.capture_tab._adapter.read_frame())
        self.assertFalse(self.capture_tab.capture_btn.isEnabled())

        svc.confirm_current_context()
        uid = self._capture_one(brightness=20)

        # 采集保存信号 -> 索引页、发送页都已刷新
        panel = self.window.image_browser_panel
        assert panel is not None
        self.assertEqual(panel.image_table.rowCount(), 1)
        self.assertTrue(panel.image_table.isColumnHidden(4))
        self.assertTrue(self.transfer_tab.image_table.isColumnHidden(4))
        self.assertEqual(panel.image_table.item(0, 4).text(), uid)
        self.assertEqual(self.transfer_tab.image_table.rowCount(), 1)
        image = self.ctx.images.get(uid)
        self.assertEqual(image.brightness, 20)
        self.assertFalse(image.sent)
        self.assertTrue(Path(image.raw_image_path).is_file())  # 保留原图供降级

        port, pacs_out = self._start_pacs("vl_and_sc")
        self._configure_receiver(port)
        self.transfer_tab.set_checked([uid])
        self.transfer_tab.send_selected_btn.click()
        self.transfer_tab.wait_for_idle()

        self.assertTrue(self.ctx.images.get(uid).sent, self.transfer_tab.feedback_label.text())
        received = pacs_out / patient.patient_id / exam.study_instance_uid / f"{uid}.dcm"
        ds = pydicom.dcmread(str(received))
        self.assertEqual(str(ds.PatientName), "全链路患者")
        self.assertEqual(ds.PixelData, pydicom.dcmread(image.file_path).PixelData)
        self.assertIn("已发送: 1", panel.stats_label.text())  # transfer_completed -> 索引页刷新

        # 一致性体检：采集原图、降级文件都不在 DICOM 目录，不应报孤儿
        self.assertFalse(self.ctx.image_index_service.run_consistency_check().has_issues)

    def test_capture_then_secondary_capture_fallback_uses_retained_png(self) -> None:
        svc = self.ctx.patient_exam_service
        patient = svc.create_patient(name="降级患者", sex="F")
        exam = svc.create_exam_and_activate(patient_id=patient.patient_id, exam_type="电子肠镜")
        svc.confirm_current_context()
        uid = self._capture_one(brightness=-15)
        image = self.ctx.images.get(uid)

        port, pacs_out = self._start_pacs("sc_only")
        self._configure_receiver(port)
        self.transfer_tab.confirm_fallback = lambda n: True
        self.transfer_tab.set_checked([uid])
        self.transfer_tab.send_selected_btn.click()
        self.transfer_tab.wait_for_idle()

        self.assertTrue(self.ctx.images.get(uid).sent, self.transfer_tab.feedback_label.text())
        received = list((pacs_out / patient.patient_id / exam.study_instance_uid).glob("*.dcm"))
        self.assertEqual(len(received), 1)
        ds = pydicom.dcmread(str(received[0]))
        self.assertEqual(str(ds.SOPClassUID), SECONDARY_CAPTURE_IMAGE_STORAGE)
        self.assertNotEqual(ds.SOPInstanceUID, uid)
        self.assertEqual(ds.StudyInstanceUID, exam.study_instance_uid)
        # 采集模块写的 PNG 原图经解码重编码后，像素与原 VL 文件完全一致
        self.assertEqual(ds.PixelData, pydicom.dcmread(image.file_path).PixelData)

    def test_closing_window_stops_capture_preview_thread(self) -> None:
        self.capture_tab.device_combo.setCurrentIndex(self.capture_tab.device_combo.findData("mock"))
        self.capture_tab.connect_btn.click()
        worker = self.capture_tab._preview_worker
        self.assertIsNotNone(worker)
        self.assertTrue(worker.isRunning())
        self.window.show()
        self.assertTrue(self.window.close())
        self.assertFalse(worker.isRunning())
        self.assertIsNone(self.capture_tab._adapter)

    def test_session_changes_after_placeholders_are_really_deleted(self) -> None:
        # 真实运行时，被替换掉的占位页会在事件循环里真正销毁；之后再改当前检查不能报错，
        # 顶部上下文栏和采集页都要收到通知（真机测试时发现：确认上下文报 QLabel has been deleted）
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        svc = self.ctx.patient_exam_service
        patient = svc.create_patient(name="占位页回归", sex="F", birth_date="20010101")
        svc.create_exam_and_activate(patient_id=patient.patient_id, exam_type="电子胃镜", body_part="STOMACH")
        self.assertIn("待核对", self.window.top_context_bar.text())
        svc.confirm_current_context()
        self.assertIn("已核对", self.window.top_context_bar.text())

        tab = self.capture_tab
        tab.device_combo.setCurrentIndex(tab.device_combo.findData("mock"))
        tab.connect_btn.click()
        tab._stop_worker()
        tab._on_frame_ready(tab._adapter.read_frame())
        self.assertTrue(tab.capture_btn.isEnabled())

    def test_preview_applies_brightness_and_contrast_live(self) -> None:
        # 真机测试 3.7 发现：拖滑块预览不变，只有存图时才生效；PRD FR-06 要求预览实时变化
        from endoscope_console.capture.device_adapter import CapturedFrame

        tab = self.capture_tab
        frame = CapturedFrame(width=8, height=8, rgb_bytes=bytes([100]) * (8 * 8 * 3))

        def center_gray() -> int:
            image = tab.preview_label.pixmap().toImage()
            return image.pixelColor(image.width() // 2, image.height() // 2).red()

        tab._on_frame_ready(frame)
        self.assertEqual(center_gray(), 100)
        tab.brightness_slider.setValue(50)
        tab._on_frame_ready(frame)
        self.assertEqual(center_gray(), 150)
        tab.contrast_slider.setValue(100)  # (100-128)*2+128+50 = 122
        tab._on_frame_ready(frame)
        self.assertEqual(center_gray(), 122)

    def test_param_sliders_keep_their_geometry_while_values_change(self) -> None:
        # 真机测试反馈：拖亮度滑块时，数值标签从 "0" 变成 "-100" 会变宽，把滑块挤短，看起来在抖
        tab = self.capture_tab
        self.window.resize(1280, 800)
        self.window.show()
        self.window.tabs.setCurrentWidget(tab)
        QApplication.processEvents()
        geometries = set()
        for value in (0, 5, -5, 50, -100, 100, 0):
            tab.brightness_slider.setValue(value)
            QApplication.processEvents()
            geometries.add((tab.brightness_slider.geometry().getRect(), tab.contrast_slider.geometry().getRect()))
        self.assertEqual(len(geometries), 1, geometries)
        self.assertEqual(tab.brightness_value_label.text(), "0")
        tab.brightness_slider.setValue(20)
        self.assertEqual(tab.brightness_value_label.text(), "+20")


if __name__ == "__main__":
    unittest.main()
