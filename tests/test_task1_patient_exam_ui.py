"""任务一自动化测试：PatientExamService 与 PyQt5 界面端到端验证。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from endoscope_console.app import configure_qt_plugin_path, create_app_context

configure_qt_plugin_path()

from PyQt5.QtWidgets import QApplication

from endoscope_console.models.domain import EndoscopicExam
from endoscope_console.ui.main_window import MainWindow


class Task1PatientExamTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        root = Path(self.tmpdir.name)
        self.ctx = create_app_context(
            db_path=root / "task1.db",
            dicom_dir=root / "dicom",
        )
        self.window = MainWindow(self.ctx.patient_exam_service)

    def tearDown(self) -> None:
        self.window.close()
        self.tmpdir.cleanup()

    def test_service_patient_update_refreshes_memory_and_resets_confirm(self) -> None:
        svc = self.ctx.patient_exam_service
        p = svc.create_patient(name="初建患者", sex="F", birth_date="1995-03-08")
        endo = svc.create_exam_and_activate(
            patient_id=p.patient_id,
            exam_type="电子肠镜",
            body_part="COLON",
            operator_name="赵技师",
        )
        self.assertFalse(endo.confirmed)
        svc.confirm_current_context()
        self.assertTrue(svc.session.is_confirmed)

        # 修改患者姓名后，内存中的 EndoscopicExam 同步更新且重置为待确认
        svc.update_patient(
            patient_id=p.patient_id,
            name="修正后患者",
            sex="F",
            birth_date="19950308",
        )
        active = svc.session.current_exam
        self.assertIsNotNone(active)
        assert active is not None
        self.assertEqual(active.patient_name, "修正后患者")
        self.assertFalse(active.confirmed)

        logs = self.ctx.audits.list_recent(10)
        actions = {item.action for item in logs}
        self.assertTrue(
            {"PATIENT_CREATE", "EXAM_CREATE", "CONTEXT_CONFIRM", "PATIENT_UPDATE"}.issubset(
                actions
            )
        )

    def test_ui_end_to_end_memory_endoscopic_exam_matches_form(self) -> None:
        tab = self.window.patient_exam_tab
        capture_tab = self.window.capture_tab

        # 初始状态：无内存对象，任务二采集锁定
        self.assertIsNone(self.ctx.session.current_exam)
        self.assertFalse(capture_tab.capture_demo_btn.isEnabled())

        # 反向测试：姓名为空新建患者被拦截
        tab.name_input.setText("   ")
        tab.create_patient_btn.click()
        self.assertIn("必填", tab.feedback_label.text())
        self.assertEqual(tab.patient_table.rowCount(), 0)

        # 正向测试：界面填写患者资料并新建
        tab.name_input.setText("王虚构")
        sex_m_idx = tab.sex_combo.findData("M")
        tab.sex_combo.setCurrentIndex(sex_m_idx)
        tab.birth_date_input.setText("1985-10-20")
        tab.create_patient_btn.click()

        self.assertEqual(tab.patient_table.rowCount(), 1)
        self.assertEqual(tab.patient_id_display.text(), "P000001")
        self.assertTrue(tab.create_exam_btn.isEnabled())

        # 界面填写检查信息并创建 EndoscopicExam 载入内存
        tab.exam_type_combo.setCurrentText("电子胃镜")
        tab.body_part_combo.setCurrentText("STOMACH")
        tab.operator_input.setText("李技师")
        tab.create_exam_btn.click()

        # 检验 1：内存里一直存在该 EndoscopicExam 对象，且与界面输入完全一致
        mem_exam = self.ctx.session.current_exam
        self.assertIsInstance(mem_exam, EndoscopicExam)
        assert mem_exam is not None
        self.assertEqual(mem_exam.patient_id, "P000001")
        self.assertEqual(mem_exam.patient_name, "王虚构")
        self.assertEqual(mem_exam.patient_sex, "M")
        self.assertEqual(mem_exam.patient_birth_date, "19851020")
        self.assertEqual(mem_exam.exam_type, "电子胃镜")
        self.assertEqual(mem_exam.body_part, "STOMACH")
        self.assertEqual(mem_exam.operator_name, "李技师")
        self.assertFalse(mem_exam.confirmed)

        self.assertEqual(tab.review_fields["姓名"].text(), "王虚构")
        self.assertEqual(tab.review_fields["检查类型"].text(), "电子胃镜")
        self.assertEqual(tab.review_fields["检查部位"].text(), "胃")
        self.assertEqual(tab.review_fields["出生日期"].text(), "1985-10-20")

        # 未确认上下文前，任务二采集仍锁定
        self.assertFalse(capture_tab.capture_demo_btn.isEnabled())
        self.assertTrue(tab.confirm_context_btn.isEnabled())

        # 点击确认上下文：任务二解锁，且顶部常驻栏与任务二展示同一内存对象
        tab.confirm_context_btn.click()
        self.assertTrue(self.ctx.session.is_confirmed)
        self.assertTrue(capture_tab.capture_demo_btn.isEnabled())
        self.assertIn("王虚构", self.window.top_context_bar.text())
        self.assertIn(mem_exam.exam_id, capture_tab.active_exam_detail.text())
        self.assertNotIn(hex(id(mem_exam)), capture_tab.active_exam_detail.text())

        # 切回任务一新建第二次检查：内存对象切换并自动重置为待确认
        tab.exam_type_combo.setCurrentText("电子肠镜")
        tab.body_part_combo.setCurrentText("COLON")
        tab.create_exam_btn.click()
        self.assertEqual(tab.exam_table.rowCount(), 2)
        new_exam = self.ctx.session.current_exam
        assert new_exam is not None
        self.assertNotEqual(new_exam.exam_id, mem_exam.exam_id)
        self.assertEqual(new_exam.exam_type, "电子肠镜")
        self.assertFalse(new_exam.confirmed)
        self.assertFalse(capture_tab.capture_demo_btn.isEnabled())


    def test_patient_switch_and_clear_lock_capture(self):
        tab = self.window.patient_exam_tab
        for name in ("模拟甲", "模拟乙"):
            tab.name_input.setText(name)
            tab.create_patient_btn.click()
            self.assertIsNone(self.ctx.session.current_exam)
            self.assertFalse(tab.goto_capture_btn.isEnabled())
            tab.body_part_combo.setCurrentText("胃")
            tab.create_exam_btn.click()
            tab.confirm_context_btn.click()
            self.assertTrue(self.ctx.session.is_confirmed)
            self.assertEqual(self.ctx.session.current_exam.body_part, "STOMACH")
        tab.clear_patient_btn.click()
        self.assertIsNone(self.ctx.session.current_exam)
        self.assertFalse(tab.goto_capture_btn.isEnabled())


if __name__ == "__main__":
    unittest.main()
