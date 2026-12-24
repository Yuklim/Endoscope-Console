"""第二部分（成员 B）自动化测试：数据库索引查询、缩略图/标签读回、一致性体检、CSV 导出与主干装配。"""

from __future__ import annotations

import csv
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from endoscope_console.app import configure_qt_plugin_path, create_app_context

configure_qt_plugin_path()

from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QApplication, QWidget

from endoscope_console.capture.device_adapter import MockDeviceAdapter
from endoscope_console.config import PROTOCOL_SUCCESS_MESSAGE
from endoscope_console.dicom.encoder import DicomEncoder
from endoscope_console.models.domain import ImageInstance, TransferAttempt
from endoscope_console.models.enums import ImageStatus, TransferResult
from endoscope_console.ui.main_window import MainWindow


class _DummyCaptureTab(QWidget):
    image_saved = pyqtSignal(str)


class _DummyTransferTab(QWidget):
    transfer_completed = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self.refresh_calls = 0

    def refresh_images(self) -> None:
        self.refresh_calls += 1


class Task2DbIndexTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.db_path = self.root / "db_index.db"
        self.dicom_dir = self.root / "dicom"
        self.ctx = create_app_context(
            db_path=self.db_path,
            dicom_dir=self.dicom_dir,
            run_startup_consistency_check=False,
        )
        self.encoder = DicomEncoder()
        self.adapter = MockDeviceAdapter(width=64, height=64)
        self.adapter.connect()

    def tearDown(self) -> None:
        self.adapter.disconnect()
        self.tmpdir.cleanup()

    def test_portable_paths_and_legacy_absolute_paths(self) -> None:
        self._seed_sample_data()
        with self.ctx.db.connect() as conn:
            paths = [r[0] for r in conn.execute("SELECT file_path FROM images")]
            self.assertTrue(all(path.startswith("dicom/") for path in paths))
        moved = self.root / "迁移"
        moved.mkdir()
        self.db_path.rename(moved / self.db_path.name)
        self.dicom_dir.rename(moved / "dicom")
        ctx = create_app_context(db_path=moved / self.db_path.name, dicom_dir=moved / "dicom")
        self.assertFalse(ctx.startup_report.has_issues)
        with ctx.db.connect() as conn:
            conn.execute("UPDATE images SET file_path=? WHERE file_path=?",
                         (str(moved / paths[0]), paths[0]))
        self.assertEqual(ctx.images.list_all_file_paths(), {str(moved / p) for p in paths})
        self.assertFalse(ctx.image_index_service.run_consistency_check().has_issues)

    def _seed_sample_data(self) -> dict[str, object]:
        """写入 2 名患者、2 次检查、3 张真实 DICOM 图像（分别处于 SAVED/SENT/SEND_FAILED）。"""
        svc = self.ctx.patient_exam_service
        p1 = svc.create_patient(name="陈测试", sex="M", birth_date="19860203")
        p2 = svc.create_patient(name="林虚构", sex="F", birth_date="19940915")

        e1 = svc.create_exam_and_activate(
            patient_id=p1.patient_id,
            exam_type="电子胃镜",
            body_part="STOMACH",
            operator_name="王技师",
        )
        e2 = svc.create_exam_and_activate(
            patient_id=p2.patient_id,
            exam_type="电子肠镜",
            body_part="COLON",
            operator_name="李技师",
        )

        # 图像 1：患者 1，已发送成功（sent=True）
        enc1 = self.encoder.encode_and_save(
            e1, self.adapter.read_frame(), storage=self.ctx.local_storage, instance_number=1
        )
        img1 = self.ctx.images.create(
            ImageInstance(
                sop_instance_uid=enc1.sop_instance_uid,
                exam_id=e1.exam_id,
                patient_id=p1.patient_id,
                series_instance_uid=e1.series_instance_uid,
                instance_number=1,
                sop_class_uid=enc1.sop_class_uid,
                transfer_syntax_uid=enc1.transfer_syntax_uid,
                file_path=str(enc1.file_path),
                captured_at="2026-12-01T09:10:00",
                saved_at="2026-12-01T09:10:02",
                status=ImageStatus.SENT,
                sent=True,
            )
        )
        a1 = self.ctx.transfer_attempts.create(
            TransferAttempt(
                sop_instance_uid=img1.sop_instance_uid,
                target_host="127.0.0.1",
                target_port=11112,
                calling_ae_title="ENDO_SCU",
                called_ae_title="PACS_B",
                sop_class_uid=img1.sop_class_uid,
                started_at="2026-12-01T09:11:00",
            )
        )
        self.ctx.transfer_attempts.finish(
            a1.attempt_id,
            result=TransferResult.SUCCESS,
            dicom_status="0x0000",
            message=PROTOCOL_SUCCESS_MESSAGE,
        )

        # 图像 2：患者 1，发送失败（sent=False）
        enc2 = self.encoder.encode_and_save(
            e1, self.adapter.read_frame(), storage=self.ctx.local_storage, instance_number=2
        )
        img2 = self.ctx.images.create(
            ImageInstance(
                sop_instance_uid=enc2.sop_instance_uid,
                exam_id=e1.exam_id,
                patient_id=p1.patient_id,
                series_instance_uid=e1.series_instance_uid,
                instance_number=2,
                sop_class_uid=enc2.sop_class_uid,
                transfer_syntax_uid=enc2.transfer_syntax_uid,
                file_path=str(enc2.file_path),
                captured_at="2026-12-02T14:20:00",
                saved_at="2026-12-02T14:20:02",
                status=ImageStatus.SEND_FAILED,
                sent=False,
            )
        )
        a2 = self.ctx.transfer_attempts.create(
            TransferAttempt(
                sop_instance_uid=img2.sop_instance_uid,
                target_host="127.0.0.1",
                target_port=11112,
                calling_ae_title="ENDO_SCU",
                called_ae_title="PACS_B",
                sop_class_uid=img2.sop_class_uid,
                started_at="2026-12-02T14:21:00",
            )
        )
        self.ctx.transfer_attempts.finish(
            a2.attempt_id,
            result=TransferResult.FAILED,
            dicom_status="0x0110",
            failure_stage="response",
            message="对端处理失败",
        )

        # 图像 3：患者 2，仅本地保存未发送（sent=False）
        enc3 = self.encoder.encode_and_save(
            e2, self.adapter.read_frame(), storage=self.ctx.local_storage, instance_number=1
        )
        img3 = self.ctx.images.create(
            ImageInstance(
                sop_instance_uid=enc3.sop_instance_uid,
                exam_id=e2.exam_id,
                patient_id=p2.patient_id,
                series_instance_uid=e2.series_instance_uid,
                instance_number=1,
                sop_class_uid=enc3.sop_class_uid,
                transfer_syntax_uid=enc3.transfer_syntax_uid,
                file_path=str(enc3.file_path),
                brightness=15,
                contrast=-10,
                captured_at="2026-12-03T10:00:00",
                saved_at="2026-12-03T10:00:02",
                status=ImageStatus.SAVED,
                sent=False,
            )
        )

        return {"p1": p1, "p2": p2, "e1": e1, "e2": e2, "img1": img1, "img2": img2, "img3": img3}

    def test_search_detail_consistency_and_csv_export(self) -> None:
        data = self._seed_sample_data()
        idx_svc = self.ctx.image_index_service
        img1: ImageInstance = data["img1"]  # type: ignore[assignment]
        img2: ImageInstance = data["img2"]  # type: ignore[assignment]
        img3: ImageInstance = data["img3"]  # type: ignore[assignment]

        # 统计摘要
        stats = idx_svc.get_database_stats()
        self.assertEqual(stats.total_patients, 2)
        self.assertEqual(stats.total_exams, 2)
        self.assertEqual(stats.total_images, 3)
        self.assertEqual(stats.sent_images, 1)
        self.assertEqual(stats.unsent_images, 2)
        self.assertEqual(stats.failed_images, 1)

        # 多条件筛选：患者名、状态、sent、日期范围、无结果
        self.assertEqual(len(idx_svc.search_images(patient_keyword="陈测试")), 2)
        self.assertEqual(len(idx_svc.search_images(status=ImageStatus.SEND_FAILED)), 1)
        self.assertEqual(len(idx_svc.search_images(sent=False)), 2)
        self.assertEqual(
            len(idx_svc.search_images(date_from="2026-12-02", date_to="2026-12-03")), 2
        )
        self.assertEqual(idx_svc.search_images(patient_keyword="不存在的患者"), [])

        # 单图详情 + DICOM 标签读回 + 缩略图解码
        detail = idx_svc.get_image_detail(img1.sop_instance_uid)
        self.assertIsNotNone(detail)
        assert detail is not None
        self.assertTrue(detail.file_readable)
        self.assertEqual(detail.dicom_tags["PatientName"], "陈测试")
        self.assertEqual(detail.dicom_tags["Modality"], "ES")
        self.assertEqual(detail.dicom_tags["Resolution"], "64 x 64")
        # UID 后附标准名称，技师不用记编号也能核对类型（真机测试 3.12 反馈）
        self.assertIn("VL Endoscopic Image Storage", detail.dicom_tags["SOPClassUID"])
        self.assertIn("Explicit VR Little Endian", detail.dicom_tags["TransferSyntaxUID"])
        self.assertEqual(len(detail.transfer_attempts), 1)

        thumb = idx_svc.load_dicom_rgb(img3.file_path)
        self.assertIsNotNone(thumb)
        assert thumb is not None
        self.assertEqual((thumb.width, thumb.height), (64, 64))
        self.assertEqual(len(thumb.rgb_bytes), 64 * 64 * 3)

        # 一致性体检：删掉 img2 硬盘文件 + 放入一个孤儿 .dcm
        img2_path = Path(img2.file_path)
        backup_bytes = img2_path.read_bytes()
        img2_path.unlink()

        orphan_path = self.dicom_dir / "P000001" / "orphan" / "2.25.888888.dcm"
        orphan_path.parent.mkdir(parents=True, exist_ok=True)
        orphan_path.write_bytes(b"orphan-dcm")

        report = idx_svc.run_consistency_check()
        self.assertTrue(report.has_issues)
        self.assertEqual(report.missing_uids, [img2.sop_instance_uid])
        self.assertEqual(report.orphan_files, [orphan_path])
        self.assertTrue(orphan_path.exists())  # 绝不静默删孤儿文件
        self.assertEqual(
            self.ctx.images.get(img2.sop_instance_uid).status, ImageStatus.FILE_MISSING
        )

        # 恢复文件后再体检：最近一次发送失败，状态应还原为 SEND_FAILED，而不是抹成 SAVED
        img2_path.write_bytes(backup_bytes)
        report2 = idx_svc.run_consistency_check()
        self.assertEqual(report2.missing_uids, [])
        self.assertEqual(report2.restored_uids, [img2.sop_instance_uid])
        self.assertEqual(
            self.ctx.images.get(img2.sop_instance_uid).status, ImageStatus.SEND_FAILED
        )

        # CSV 导出验证
        csv_path = self.root / "exports" / "transfers.csv"
        exported_count = idx_svc.export_transfer_records_csv(csv_path)
        self.assertEqual(exported_count, 2)
        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual(len(rows), 3)  # 表头 + 2 条记录
        self.assertEqual(rows[0][1], "SOP Instance UID")
        self.assertEqual(rows[1][14], "FAILED")
        self.assertEqual(rows[2][14], "SUCCESS")

        # 启动自动体检验证：删掉 img1 后重新初始化 AppContext 自动标 FILE_MISSING
        Path(img1.file_path).unlink()
        reopened = create_app_context(
            db_path=self.db_path,
            dicom_dir=self.dicom_dir,
            run_startup_consistency_check=True,
        )
        self.assertEqual(
            reopened.images.get(img1.sop_instance_uid).status, ImageStatus.FILE_MISSING
        )

    def test_consistency_detects_corrupt_and_mismatched_files(self) -> None:
        data = self._seed_sample_data()
        idx_svc = self.ctx.image_index_service
        img1: ImageInstance = data["img1"]  # type: ignore[assignment]
        img3: ImageInstance = data["img3"]  # type: ignore[assignment]

        # img3 被截断成垃圾内容；img1 被另一张图（img3 的原文件）覆盖
        img3_bytes = Path(img3.file_path).read_bytes()
        Path(img3.file_path).write_bytes(b"not a dicom file")
        Path(img1.file_path).write_bytes(img3_bytes)
        # 写盘中途崩溃留下的临时文件
        tmp_file = Path(img1.file_path).with_suffix(".dcm.tmp")
        tmp_file.write_bytes(b"partial")

        report = idx_svc.run_consistency_check()
        self.assertCountEqual(
            report.missing_uids, [img1.sop_instance_uid, img3.sop_instance_uid]
        )
        self.assertIn("不是有效的 DICOM", report.missing_reasons[img3.sop_instance_uid])
        self.assertIn("不一致", report.missing_reasons[img1.sop_instance_uid])
        self.assertEqual(report.temp_files, [tmp_file])
        self.assertTrue(tmp_file.exists())  # 只报告不删除
        self.assertEqual(
            self.ctx.images.get(img3.sop_instance_uid).status, ImageStatus.FILE_MISSING
        )

    def test_startup_recovers_interrupted_transfer_as_unknown(self) -> None:
        data = self._seed_sample_data()
        img3: ImageInstance = data["img3"]  # type: ignore[assignment]
        # 模拟发送途中程序退出：尝试记录停在 SENDING，图像状态停在 SENDING
        pending = self.ctx.transfer_attempts.create(
            TransferAttempt(
                sop_instance_uid=img3.sop_instance_uid,
                target_host="127.0.0.1",
                target_port=11112,
                calling_ae_title="ENDO_SCU",
                called_ae_title="PACS_B",
                sop_class_uid=img3.sop_class_uid,
                started_at="2026-12-03T11:00:00",
            )
        )
        self.ctx.images.update_status(img3.sop_instance_uid, ImageStatus.SENDING)

        reopened = create_app_context(db_path=self.db_path, dicom_dir=self.dicom_dir)
        report = reopened.startup_report
        assert report is not None
        self.assertEqual(report.interrupted_transfers, 1)
        self.assertTrue(report.has_issues)

        last = reopened.transfer_attempts.list_by_image(img3.sop_instance_uid)[-1]
        self.assertEqual(last.attempt_id, pending.attempt_id)
        self.assertEqual(last.result, TransferResult.UNKNOWN)
        self.assertIsNotNone(last.finished_at)
        image = reopened.images.get(img3.sop_instance_uid)
        self.assertEqual(image.status, ImageStatus.UNKNOWN)
        self.assertFalse(image.sent)
        self.assertEqual(reopened.audits.list_recent(1)[0].action, "STARTUP_SELF_CHECK")

        # 主窗口要把启动自检结果提示出来，打开该页后标记消失
        window = MainWindow(
            reopened.patient_exam_service,
            image_index_service=reopened.image_index_service,
            startup_report=report,
        )
        try:
            panel = window.image_browser_panel
            assert panel is not None
            idx = window.tabs.indexOf(panel)
            self.assertIn("⚠", window.tabs.tabText(idx))
            self.assertIn("启动自检发现异常", panel.feedback_label.text())
            window.tabs.setCurrentIndex(idx)
            self.assertNotIn("⚠", window.tabs.tabText(idx))
        finally:
            window.close()

        # 再次启动时已没有中断记录，不重复报告
        again = create_app_context(db_path=self.db_path, dicom_dir=self.dicom_dir)
        assert again.startup_report is not None
        self.assertEqual(again.startup_report.interrupted_transfers, 0)

    def test_filter_input_validation_escaping_and_export_safety(self) -> None:
        data = self._seed_sample_data()
        idx_svc = self.ctx.image_index_service
        img2: ImageInstance = data["img2"]  # type: ignore[assignment]

        # 日期写错或起止颠倒：报错，而不是静默返回空列表
        with self.assertRaises(ValueError):
            idx_svc.search_images(date_from="2026/12/01")
        with self.assertRaises(ValueError):
            idx_svc.search_images(date_from="2026-12-03", date_to="2026-12-01")
        with self.assertRaises(ValueError):
            idx_svc.export_transfer_records_csv(self.root / "x.csv", date_to="12-01")

        # % 和 _ 按普通字符匹配，不当通配符
        self.assertEqual(idx_svc.search_images(patient_keyword="%"), [])
        self.assertEqual(idx_svc.search_images(patient_keyword="_"), [])

        # 日志脱敏覆盖中文关键字
        entry = self.ctx.audits.record(
            action="CONFIG", target_type="x", target_id="1", result="SUCCESS",
            summary="接收端密码=abc123",
        )
        self.assertNotIn("abc123", entry.summary)

        # 以 = 开头的说明在 CSV 里加单引号，Excel 打开不会当公式执行
        attempt = self.ctx.transfer_attempts.create(
            TransferAttempt(
                sop_instance_uid=img2.sop_instance_uid,
                target_host="127.0.0.1",
                target_port=11112,
                calling_ae_title="ENDO_SCU",
                called_ae_title="PACS_B",
                sop_class_uid=img2.sop_class_uid,
                started_at="2026-12-04T08:00:00",
            )
        )
        self.ctx.transfer_attempts.finish(
            attempt.attempt_id, result=TransferResult.FAILED, message="=HYPERLINK(\"x\")"
        )
        out = self.root / "safe.csv"
        idx_svc.export_transfer_records_csv(out)
        with out.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[1][17], "'=HYPERLINK(\"x\")")

    def test_ui_date_error_selection_and_thumbnail_labels(self) -> None:
        data = self._seed_sample_data()
        img2: ImageInstance = data["img2"]  # type: ignore[assignment]
        window = MainWindow(
            self.ctx.patient_exam_service,
            image_index_service=self.ctx.image_index_service,
        )
        try:
            panel = window.image_browser_panel
            assert panel is not None
            self.assertEqual(panel.image_table.rowCount(), 3)

            # 日期写错：提示错误，列表保持原样
            panel.date_from_input.setText("2026/12/01")
            panel.search_btn.click()
            self.assertIn("YYYY-MM-DD", panel.feedback_label.text())
            self.assertEqual(panel.image_table.rowCount(), 3)
            panel.date_from_input.clear()

            # 选中第 2 行后刷新，选中项不跳回第 1 行
            panel.image_table.selectRow(1)
            selected_uid = panel._selected_uid()
            panel.refresh_all()
            self.assertEqual(panel._selected_uid(), selected_uid)

            # 文件在但像素解不出 -> "无预览"；文件删掉 -> "缺失"
            row_of = {
                panel._rows_cache[i].image.sop_instance_uid: i
                for i in range(panel.image_table.rowCount())
            }
            Path(img2.file_path).write_bytes(b"not a dicom file")
            panel.refresh_images()
            self.assertEqual(
                panel.image_table.item(row_of[img2.sop_instance_uid], 0).text(), "无预览"
            )
            Path(img2.file_path).unlink()
            panel.refresh_images()
            self.assertEqual(
                panel.image_table.item(row_of[img2.sop_instance_uid], 0).text(), "缺失"
            )
        finally:
            window.close()

    def test_main_window_wires_real_transfer_tab(self) -> None:
        from endoscope_console.ui.transfer_tab import TransferTab

        data = self._seed_sample_data()
        window = MainWindow(
            self.ctx.patient_exam_service,
            image_index_service=self.ctx.image_index_service,
        )
        try:
            tab = TransferTab(self.ctx.transfer_service, self.ctx.session)
            window.attach_transfer_tab(tab)
            self.assertIs(window.transfer_tab, tab)
            self.assertEqual(window.tabs.tabText(window.tabs.indexOf(tab)), "任务三：发送到 PACS")

            # 当前检查是 e2（最后创建），未发送图像 1 张；采集保存信号到来后发送页随之刷新
            self.assertEqual(tab.image_table.rowCount(), 1)
            self.ctx.session.set_active_exam(data["e1"], auto_confirm=True)
            self.assertEqual(tab.image_table.rowCount(), 1)  # e1 只有 img2 未发送
            dummy_capture = _DummyCaptureTab()
            window.attach_capture_tab(dummy_capture)
            self.ctx.images.update_status(
                data["img1"].sop_instance_uid, ImageStatus.SAVED, sent=False  # type: ignore[union-attr]
            )
            dummy_capture.image_saved.emit(data["img1"].sop_instance_uid)  # type: ignore[union-attr]
            self.assertEqual(tab.image_table.rowCount(), 2)

            # 发送进行中不允许关闭主窗口
            window.show()
            tab._worker = object()  # type: ignore[assignment]  # 模拟后台线程在跑
            from PyQt5.QtWidgets import QMessageBox

            original_warning = QMessageBox.warning
            QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)  # type: ignore[assignment]
            try:
                self.assertFalse(window.close())
                self.assertTrue(window.isVisible())
            finally:
                QMessageBox.warning = original_warning  # type: ignore[assignment]
                tab._worker = None
        finally:
            window.close()

    def test_ui_image_browser_panel_and_main_window_wiring(self) -> None:
        data = self._seed_sample_data()
        img2: ImageInstance = data["img2"]  # type: ignore[assignment]
        e1 = data["e1"]

        window = MainWindow(
            self.ctx.patient_exam_service,
            image_index_service=self.ctx.image_index_service,
        )
        try:
            panel = window.image_browser_panel
            self.assertIsNotNone(panel)
            assert panel is not None

            # 初始加载 3 条图像与统计文案
            self.assertEqual(panel.image_table.rowCount(), 3)
            self.assertTrue(panel.empty_state_label.isHidden())
            self.assertIn("已存图像: 3", panel.stats_label.text())
            self.assertGreater(panel.dicom_tag_table.rowCount(), 5)

            # 按「发送失败」筛选 -> 只剩 1 条
            fail_idx = panel.status_filter_combo.findData(ImageStatus.SEND_FAILED.value)
            panel.status_filter_combo.setCurrentIndex(fail_idx)
            self.assertEqual(panel.image_table.rowCount(), 1)
            self.assertEqual(panel.attempt_table.rowCount(), 1)

            # 无匹配筛选 -> 显示空状态提示且不报错
            panel.patient_filter_input.setText("查无此人")
            panel.search_btn.click()
            self.assertEqual(panel.image_table.rowCount(), 0)
            self.assertFalse(panel.empty_state_label.isHidden())
            self.assertFalse(panel.locate_file_btn.isEnabled())

            # 重置筛选 + 勾选「仅看当前检查」联动 ExamSession
            panel.reset_filter_btn.click()
            self.assertEqual(panel.image_table.rowCount(), 3)
            self.ctx.session.set_active_exam(e1, auto_confirm=True)
            panel.only_current_exam_cb.setChecked(True)
            self.assertEqual(panel.image_table.rowCount(), 2)

            # 手动删除 img2 并点击「文件一致性体检」-> 标红并提示异常
            panel.reset_filter_btn.click()
            Path(img2.file_path).unlink()
            panel.check_consistency_btn.click()
            self.assertIn("文件缺失 1 条", panel.feedback_label.text())
            self.assertIn("文件缺失: 1", panel.stats_label.text())

            # 导出 CSV 并核对操作日志表出现导出记录
            out_csv = self.root / "ui_export.csv"
            count = panel.export_csv_to(str(out_csv))
            self.assertEqual(count, 2)
            self.assertTrue(out_csv.is_file())
            self.assertGreater(panel.audit_table.rowCount(), 0)

            # 验证主干总装钩子：挂载成员 A / C Tab 后信号自动联动刷新
            dummy_capture = _DummyCaptureTab()
            dummy_transfer = _DummyTransferTab()
            window.attach_capture_tab(dummy_capture)
            window.attach_transfer_tab(dummy_transfer)

            dummy_capture.image_saved.emit("2.25.dummy")
            self.assertEqual(dummy_transfer.refresh_calls, 1)
            dummy_transfer.transfer_completed.emit("2.25.dummy")
            self.assertEqual(dummy_transfer.refresh_calls, 2)
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
