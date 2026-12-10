"""DICOM 通信日志测试：逐步记录关联/协商/请求/响应，能区分各类失败，可按图像导出。

用真实的模拟 PACS（tools/mock_pacs_scp.py）跑每种情况，不用替身，确认日志内容来自真实的网络交互。
"""

from __future__ import annotations

import os
import re
import socket
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from endoscope_console.app import configure_qt_plugin_path, create_app_context

configure_qt_plugin_path()

from PyQt5.QtWidgets import QApplication

from endoscope_console.capture.device_adapter import MockDeviceAdapter
from endoscope_console.models.enums import TransferResult
from endoscope_console.transfer.comm_log import DicomCommLog, parse_day, status_label
from endoscope_console.ui.transfer_tab import TransferTab

_TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from mock_pacs_scp import start_mock_pacs  # noqa: E402

_PATIENT_NAME = "通信日志患者"
_OP_RE = re.compile(r"\[dicom\] \[([^\]]+)\]")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class DicomCommLogTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.ctx = create_app_context(db_path=self.root / "c.db", dicom_dir=self.root / "dicom")
        svc = self.ctx.patient_exam_service
        patient = svc.create_patient(name=_PATIENT_NAME, sex="F")
        svc.create_exam_and_activate(patient_id=patient.patient_id, exam_type="电子胃镜")
        svc.confirm_current_context()
        adapter = MockDeviceAdapter()
        adapter.connect()
        self.image = self.ctx.capture_service.confirm_capture(self.ctx.capture_service.capture(adapter))
        self.uid = self.image.sop_instance_uid
        self.servers: list[object] = []

    def tearDown(self) -> None:
        for server in self.servers:
            server.shutdown()  # type: ignore[attr-defined]
        self.tmpdir.cleanup()

    def _pacs(self, mode: str = "vl_and_sc", *, strict_ae: bool = False) -> int:
        port = _free_port()
        self.servers.append(
            start_mock_pacs(
                port=port,
                out_dir=self.root / "pacs",
                mode=mode,
                block=False,
                log_dir=self.root / "scp_logs",
                strict_ae=strict_ae,
            )
        )
        return port

    def _configure(self, port: int, called_ae: str = "MOCK_PACS") -> None:
        self.ctx.transfer_service.save_config(
            host="127.0.0.1", port=port, calling_ae_title="ENDO_SCU", called_ae_title=called_ae
        )

    def _log_for_image(self) -> str:
        return "\n".join(self.ctx.transfer_service.read_comm_log(sop_instance_uid=self.uid))

    def test_successful_send_records_the_whole_dialogue_on_both_sides(self) -> None:
        port = self._pacs()
        self._configure(port)
        self.assertTrue(self.ctx.transfer_service.test_connection().success)
        self.assertTrue(self.ctx.transfer_service.send_image(self.uid).accepted)

        lines = self.ctx.transfer_service.read_comm_log(sop_instance_uid=self.uid)
        text = "\n".join(lines)
        for expected in (
            f"C-STORE start: ENDO_SCU -> MOCK_PACS (127.0.0.1:{port}), SOP Instance UID={self.uid}",
            "Proposed context: VL Endoscopic Image Storage | Explicit VR Little Endian, Implicit VR Little Endian",
            f"Association accepted: ENDO_SCU -> MOCK_PACS (127.0.0.1:{port})",
            "Context #1 accepted: VL Endoscopic Image Storage / Explicit VR Little Endian",
            f"Sent C-STORE-RQ: MsgID=1, SOP Class=VL Endoscopic Image Storage, SOP Instance UID={self.uid}",
            "Transfer Syntax: Explicit VR Little Endian",
            "Received C-STORE-RSP: status=0x0000 (Success)",
            "Association released",
            "C-STORE finished: result=SUCCESS, status=0x0000 (Success)",
        ):
            self.assertIn(expected, text)
        # 按图像取出的是同一次通信的全部行（操作编号相同），不混入 C-ECHO
        self.assertEqual(len({_OP_RE.search(line).group(1) for line in lines}), 1)
        self.assertNotIn("C-ECHO", text)
        # 每行都有毫秒时间戳；响应行带耗时
        self.assertTrue(all(re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3} ", line) for line in lines))
        self.assertRegex(text, r"Received C-STORE-RSP: status=0x0000 \(Success\), \d+ ms")

        whole_day = "\n".join(self.ctx.transfer_service.read_comm_log())
        self.assertIn("Received C-ECHO-RSP: status=0x0000 (Success)", whole_day)
        # 日志最小化：不出现患者姓名
        self.assertNotIn(_PATIENT_NAME, whole_day)

        scp_text = "\n".join(DicomCommLog(self.root / "scp_logs").read(sop_instance_uid=self.uid))
        self.assertIn("Association requested: ENDO_SCU (127.0.0.1:", scp_text)
        self.assertIn(f"Received C-STORE-RQ: MsgID=1, SOP Class=VL Endoscopic Image Storage, SOP Instance UID={self.uid}", scp_text)
        self.assertIn("Sent C-STORE-RSP: status=0x0000 (Success)", scp_text)
        self.assertNotIn(_PATIENT_NAME, scp_text)

    def test_failures_can_be_told_apart_from_the_log(self) -> None:
        svc = self.ctx.transfer_service

        # 1) 对端不支持该 SOP Class：上下文被拒
        self._configure(self._pacs("sc_only"))
        svc.send_image(self.uid)
        self.assertIn("Context #1 rejected: VL Endoscopic Image Storage (Abstract Syntax Not Supported)", self._log_for_image())

        # 2) 对端返回存储失败状态码
        self._configure(self._pacs("reject"))
        svc.send_image(self.uid)
        self.assertIn("Received C-STORE-RSP: status=0x0110 (Processing Failure)", self._log_for_image())

        # 3) Called AE 不对，关联被拒；界面提示写出原因
        self._configure(self._pacs(strict_ae=True), called_ae="WRONG_AE")
        rejected = svc.send_image(self.uid)
        self.assertIn("reason=Called AE title not recognised", self._log_for_image())
        self.assertEqual(svc.list_attempts(self.uid)[-1].failure_stage, "association")
        self.assertIn("Called AE title not recognised", rejected.message)

        # 4) 端口没有程序监听：TCP 都没连上，阶段为 connect
        self._configure(_free_port())
        down = svc.send_image(self.uid)
        self.assertEqual(down.result, TransferResult.FAILED)
        self.assertIn("TCP connection failed", self._log_for_image())
        self.assertEqual(svc.list_attempts(self.uid)[-1].failure_stage, "connect")
        self.assertIn("无法连接到", down.message)

        finished = [line for line in self._log_for_image().splitlines() if "C-STORE finished" in line]
        self.assertEqual(len(finished), 4)
        self.assertTrue(all("result=FAILED" in line for line in finished))

    def test_export_by_image_and_audit(self) -> None:
        self._configure(self._pacs())
        svc = self.ctx.transfer_service
        svc.test_connection()
        svc.send_image(self.uid)

        out = self.root / "export" / "comm.log"
        count = svc.export_comm_log(out, date_from=date.today(), date_to=date.today(), sop_instance_uid=self.uid)
        content = out.read_text(encoding="utf-8")
        body = [line for line in content.splitlines() if line and not line.startswith("#")]
        self.assertEqual(len(body), count)
        self.assertGreater(count, 5)
        self.assertIn(f"# 图像 SOP Instance UID：{self.uid}", content)
        self.assertNotIn("C-ECHO", "\n".join(body))
        audit = self.ctx.audits.list_recent(5)[0]
        self.assertEqual((audit.action, audit.result), ("COMM_LOG_EXPORT", "SUCCESS"))

        empty = svc.export_comm_log(self.root / "export" / "none.log", date_from=date(2000, 1, 1), date_to=date(2000, 1, 1))
        self.assertEqual(empty, 0)

    def test_transfer_tab_shows_and_exports_comm_log(self) -> None:
        self._configure(self._pacs())
        self.ctx.transfer_service.send_image(self.uid)
        tab = TransferTab(self.ctx.transfer_service, self.ctx.session)
        try:
            self.assertIn("C-STORE finished: result=SUCCESS", tab.comm_log_view.toPlainText())

            tab.comm_selected_only_cb.setChecked(True)
            tab.image_table.clearSelection()
            tab.refresh_comm_log()
            self.assertIn("请先", tab.comm_count_label.text())

            tab.comm_date_input.setText("2026/13/40")
            tab.refresh_comm_log()
            self.assertIn("日期格式", tab.feedback_label.text())

            tab.comm_date_input.setText(date.today().isoformat())
            tab.comm_selected_only_cb.setChecked(False)
            target = self.root / "ui_export.log"
            suggested: list[str] = []
            tab.choose_comm_log_path = lambda s: suggested.append(s) or str(target)
            tab.comm_export_btn.click()
            self.assertTrue(target.is_file())
            self.assertIn("已导出 DICOM 通信日志", tab.feedback_label.text())
            self.assertTrue(suggested[0].endswith(f"dicom_comm_{date.today():%Y%m%d}.log"))
        finally:
            tab.wait_for_idle()
            tab.close()

    def test_helpers(self) -> None:
        self.assertEqual(parse_day("2026-12-10"), date(2026, 12, 10))
        self.assertEqual(parse_day("20261210"), date(2026, 12, 10))
        self.assertIsNone(parse_day("  "))
        with self.assertRaises(ValueError):
            parse_day("12/10/2026")
        self.assertEqual(status_label(0x0000), "0x0000 (Success)")
        self.assertEqual(status_label(0x0110), "0x0110 (Processing Failure)")
        self.assertTrue(status_label(0xA700).startswith("0xA700 (Refused: Out of Resources"))
        self.assertEqual(status_label(None), "none (no response)")


if __name__ == "__main__":
    unittest.main()
