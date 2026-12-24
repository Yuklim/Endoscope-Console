"""第三部分（成员 C）自动化测试：接收端配置、C-ECHO、C-STORE 单张/批量、失败重试、
文件缺失拦截、Secondary Capture 降级、状态待确认，以及 TransferTab 界面（后台线程）。

网络相关用例连真实的 tools/mock_pacs_scp.py（vl_and_sc / sc_only / reject 三种模式 + 未启动端口）。
"""

from __future__ import annotations

import os
import socket
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from endoscope_console.app import configure_qt_plugin_path, create_app_context

configure_qt_plugin_path()

import pydicom
from PyQt5.QtWidgets import QApplication

from endoscope_console.capture.device_adapter import CapturedFrame, MockDeviceAdapter
from endoscope_console.config import PROTOCOL_SUCCESS_MESSAGE
from endoscope_console.dicom.contract import (
    SECONDARY_CAPTURE_IMAGE_STORAGE,
    VL_ENDOSCOPIC_IMAGE_STORAGE,
)
from endoscope_console.dicom.encoder import DicomEncoder
from endoscope_console.models.domain import ImageInstance, TransferConfig
from endoscope_console.models.enums import ImageStatus, TransferResult
from endoscope_console.services.transfer_service import (
    NOT_CONFIGURED_MESSAGE,
    TransferService,
    decode_rgb_png,
)
from endoscope_console.storage.local_storage import LocalStorage
from endoscope_console.transfer.scu import DicomScu, EchoOutcome, PynetdicomScu, TransferOutcome
from endoscope_console.ui.transfer_tab import TransferTab

_TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from mock_pacs_scp import start_mock_pacs  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _encode_png(rgb: bytes, width: int, height: int) -> bytes:
    """测试用 PNG 编码器：逐行轮换 5 种滤波，用来验证解码器。"""
    bpp, stride = 3, width * 3
    out = bytearray()
    prev = bytes(stride)
    for y in range(height):
        line = rgb[y * stride : (y + 1) * stride]
        ftype = y % 5
        enc = bytearray()
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ftype == 0:
                pred = 0
            elif ftype == 1:
                pred = a
            elif ftype == 2:
                pred = b
            elif ftype == 3:
                pred = (a + b) >> 1
            else:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
            enc.append((line[i] - pred) & 0xFF)
        out.append(ftype)
        out.extend(enc)
        prev = line

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(out)))
        + chunk(b"IEND", b"")
    )


class _FakeScu(DicomScu):
    """按文件名（SOP Instance UID）返回预设结果的假 SCU，并记录调用次数。"""

    def __init__(self, outcomes: dict[str, object] | None = None) -> None:
        self.outcomes = outcomes or {}
        self.store_calls: list[str] = []

    def c_echo(self, config, *, timeout=30.0) -> EchoOutcome:
        return EchoOutcome(success=True, dicom_status="0x0000", message="fake echo ok")

    def c_store(self, config, dicom_file_path, *, timeout=30.0) -> TransferOutcome:
        uid = Path(dicom_file_path).stem
        self.store_calls.append(uid)
        outcome = self.outcomes.get(
            uid,
            TransferOutcome(result=TransferResult.SUCCESS, dicom_status="0x0000", message=PROTOCOL_SUCCESS_MESSAGE),
        )
        if isinstance(outcome, Exception):
            raise outcome
        return outcome  # type: ignore[return-value]


class _CountingScu(PynetdicomScu):
    def __init__(self) -> None:
        self.store_calls = 0

    def c_store(self, config, dicom_file_path, *, timeout=30.0):
        self.store_calls += 1
        return super().c_store(config, dicom_file_path, timeout=timeout)


class Task3TransferTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.dicom_dir = self.root / "dicom"
        self.ctx = create_app_context(
            db_path=self.root / "transfer.db",
            dicom_dir=self.dicom_dir,
            run_startup_consistency_check=False,
        )
        self.encoder = DicomEncoder()
        self.adapter = MockDeviceAdapter(width=48, height=40)
        self.adapter.connect()
        self.servers: list[object] = []

        svc = self.ctx.patient_exam_service
        self.patient = svc.create_patient(name="传输测试", sex="F", birth_date="19900101")
        self.exam = svc.create_exam_and_activate(
            patient_id=self.patient.patient_id,
            exam_type="电子胃镜",
            body_part="STOMACH",
            operator_name="技师乙",
        )

    def tearDown(self) -> None:
        for server in self.servers:
            server.shutdown()  # type: ignore[attr-defined]
        self.adapter.disconnect()
        self.tmpdir.cleanup()

    # ---------- 辅助 ----------

    def _service(self, scu: DicomScu | None = None) -> TransferService:
        return TransferService(
            scu=scu or PynetdicomScu(),
            images=self.ctx.images,
            attempts=self.ctx.transfer_attempts,
            configs=self.ctx.transfer_configs,
            exams=self.ctx.exams,
            audits=self.ctx.audits,
            encoder=self.encoder,
            fallback_storage=LocalStorage(self.root / "fallback_sc"),
            timeout=5,
        )

    def _seed_image(self, *, with_raw_png: bool = False) -> tuple[ImageInstance, CapturedFrame]:
        frame = self.adapter.read_frame()
        number = self.ctx.images.next_instance_number(self.exam.exam_id)
        enc = self.encoder.encode_and_save(
            self.exam, frame, storage=self.ctx.local_storage, instance_number=number
        )
        raw_path = None
        if with_raw_png:
            raw_path = self.root / "raw" / f"{enc.sop_instance_uid}.png"
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            raw_path.write_bytes(_encode_png(frame.rgb_bytes, frame.width, frame.height))
        image = self.ctx.images.create(
            ImageInstance(
                sop_instance_uid=enc.sop_instance_uid,
                exam_id=self.exam.exam_id,
                patient_id=self.patient.patient_id,
                series_instance_uid=self.exam.series_instance_uid,
                instance_number=number,
                sop_class_uid=enc.sop_class_uid,
                transfer_syntax_uid=enc.transfer_syntax_uid,
                file_path=str(enc.file_path),
                raw_image_path=str(raw_path) if raw_path else None,
                captured_at=frame.captured_at,
            )
        )
        return image, frame

    def _start_pacs(self, mode: str) -> tuple[int, Path]:
        port = _free_port()
        out = self.root / f"scp_{mode}_{port}"
        self.servers.append(
            start_mock_pacs(host="127.0.0.1", port=port, ae_title="MOCK_PACS", out_dir=out, mode=mode, block=False)
        )
        return port, out

    def _configure(self, svc: TransferService, port: int) -> None:
        svc.save_config(host="127.0.0.1", port=port, calling_ae_title="ENDO_SCU", called_ae_title="MOCK_PACS")

    # ---------- 服务层 ----------

    def test_schedule_persists_and_ignores_old_and_manually_sent_images(self):
        scu = _FakeScu()
        svc = self._service(scu)
        self._configure(svc, 11112)
        old, _ = self._seed_image()
        self.assertIsNone(svc.schedule())
        config_id = svc.get_config().config_id
        svc.set_schedule(config_id, 30)
        manual, _ = self._seed_image()
        queued, _ = self._seed_image()
        svc.send_image(manual.sop_instance_uid)
        svc.set_schedule(config_id, 5)
        reopened = create_app_context(db_path=self.root / "transfer.db", dicom_dir=self.dicom_dir)
        self.assertEqual(reopened.transfer_service.schedule(), (config_id, 5))
        tab = TransferTab(self._service(scu), reopened.session)
        try:
            self.assertEqual(tab.schedule_timer.interval(), 5000)
            self.assertTrue(tab.schedule_timer.isActive())
            for _ in range(2):
                tab.schedule_timer.timeout.emit()
                tab.wait_for_idle()
            self.assertEqual(scu.store_calls, [manual.sop_instance_uid, queued.sop_instance_uid])
            self.assertFalse(self.ctx.images.get(old.sop_instance_uid).sent)
        finally:
            tab.schedule_timer.stop()
            tab.close()

    def test_disable_and_change_receiver_cancel_pending_without_deleting_files(self):
        scu = _FakeScu()
        svc = self._service(scu)
        self._configure(svc, 11112)
        cid = svc.get_config().config_id
        svc.set_schedule(cid, 30)
        first, _ = self._seed_image()
        svc.set_schedule(cid, 0)
        svc.set_schedule(cid, 30)
        self.assertEqual(self.ctx.transfer_configs.scheduled_uids(cid), [])
        second, _ = self._seed_image()
        self._configure(svc, 11113)
        self.assertIsNone(svc.schedule())
        with self.assertRaises(ValueError):
            svc.set_schedule(cid, 5)
        svc.set_schedule(svc.get_config().config_id, 30)
        for config_id in [cid, svc.get_config().config_id]:
            svc.send_scheduled(config_id, lambda *_: None, lambda: False)
        self.assertEqual(scu.store_calls, [])
        for img in [first, second]:
            self.assertTrue(Path(img.file_path).exists())
            self.assertFalse(self.ctx.images.get(img.sop_instance_uid).sent)

    def test_network_retry_after_restart_to_same_pacs(self):
        port = _free_port()
        svc = self.ctx.transfer_service
        self._configure(svc, port)
        cid = svc.get_config().config_id
        svc.set_schedule(cid, 30)
        first, _ = self._seed_image()
        second, _ = self._seed_image()
        uid = first.sop_instance_uid
        tab = TransferTab(svc, self.ctx.session)
        try:
            tab.show()
            tab.schedule_timer.timeout.emit()
            tab.wait_for_idle()
            self.assertIn("下轮自动重试", tab.feedback_label.text())
            self.assertIn("等待自动重试", [
                tab.image_table.item(i, 5).text() for i in range(tab.image_table.rowCount())
            ])
            self.assertFalse(self.ctx.images.get(uid).sent)
            self.assertEqual(len(svc.list_attempts(uid)), 1)
            self.assertEqual(svc.list_attempts(second.sop_instance_uid), [])
        finally:
            tab.schedule_timer.stop()
            tab.close()

        reopened = create_app_context(db_path=self.root / "transfer.db", dicom_dir=self.dicom_dir)
        self.assertEqual(reopened.transfer_configs.scheduled_uids(cid), [uid, second.sop_instance_uid])
        out = self.root / "recovered_pacs"
        self.servers.append(start_mock_pacs(port=port, out_dir=out, block=False))
        tab = TransferTab(reopened.transfer_service, reopened.session)
        try:
            for _ in range(2):
                tab.schedule_timer.timeout.emit()
                tab.wait_for_idle()
            self.assertEqual([a.result for a in svc.list_attempts(uid)],
                             [TransferResult.FAILED, TransferResult.SUCCESS])
            self.assertEqual(len(svc.list_attempts(second.sop_instance_uid)), 1)
            self.assertEqual(reopened.transfer_configs.scheduled_uids(cid), [])
            received = {str(pydicom.dcmread(path).SOPInstanceUID) for path in out.rglob("*.dcm")}
            self.assertEqual(received, {uid, second.sop_instance_uid})
        finally:
            tab.schedule_timer.stop()
            tab.close()

    def test_network_retry_once_per_tick_and_cancel_on_target_change(self):
        scu = _FakeScu()
        svc = self._service(scu)
        self._configure(svc, 11112)
        cid = svc.get_config().config_id
        svc.set_schedule(cid, 30)
        img, _ = self._seed_image()
        uid = img.sop_instance_uid
        scu.outcomes[uid] = TransferOutcome(
            result=TransferResult.FAILED, failure_stage="association_interrupted"
        )
        for n in range(1, 4):
            result = svc.send_scheduled(cid, lambda *_: None, lambda: False)
            self.assertTrue(result.results[0].retry_pending)
            self.assertEqual(len(scu.store_calls), n)
        self._configure(svc, 11113)
        new_id = svc.get_config().config_id
        svc.set_schedule(new_id, 30)
        self.assertEqual(self.ctx.transfer_configs.scheduled_uids(new_id), [])
        self.assertEqual(self.ctx.transfer_configs.scheduled_uids(cid), [])
        self.assertFalse(svc.list_images()[0].retry_pending)

    def test_no_auto_retry_for_rejection_missing_receipt_or_manual_history(self):
        scu = _FakeScu()
        svc = self._service(scu)
        self._configure(svc, 11112)
        cid = svc.get_config().config_id
        old, _ = self._seed_image()
        svc.set_schedule(cid, 30)
        scu.outcomes[old.sop_instance_uid] = TransferOutcome(
            result=TransferResult.FAILED, failure_stage="connect"
        )
        svc.send_image(old.sop_instance_uid)
        for stage in ("association", "presentation_context", "response", "c_store", "file_check"):
            img, _ = self._seed_image()
            scu.outcomes[img.sop_instance_uid] = TransferOutcome(
                result=TransferResult.UNKNOWN if stage == "c_store" else TransferResult.FAILED,
                failure_stage=stage,
            )
        for _ in range(2):
            svc.send_scheduled(cid, lambda *_: None, lambda: False)
        self.assertEqual(len(scu.store_calls), 6)
        self.assertEqual(self.ctx.transfer_configs.scheduled_uids(cid), [])

    def test_background_transfer_does_not_block_capture_or_repeat_failures(self):
        entered, release = threading.Event(), threading.Event()

        class SlowScu(_FakeScu):
            def c_store(self, config, dicom_file_path, *, timeout=30):
                entered.set()
                release.wait(5)
                return super().c_store(config, dicom_file_path)

        scu = SlowScu()
        svc = self._service(scu)
        self._configure(svc, 11112)
        svc.set_schedule(svc.get_config().config_id, 30)
        tab = TransferTab(svc, self.ctx.session)
        first, _ = self._seed_image()
        scu.outcomes[first.sop_instance_uid] = TransferOutcome(
            result=TransferResult.UNKNOWN, message="未收到响应"
        )
        try:
            tab.schedule_timer.timeout.emit()
            self.assertTrue(entered.wait(2))
            worker = tab._worker
            tab.schedule_timer.timeout.emit()
            tab.send_images([first.sop_instance_uid])
            self.assertIs(tab._worker, worker)
            second, _ = self._seed_image()
            self._app.processEvents()
            self.assertTrue(tab.is_busy)
            release.set()
            tab.wait_for_idle()
            self.assertFalse(self.ctx.images.get(second.sop_instance_uid).sent)
            scu.outcomes[second.sop_instance_uid] = RuntimeError("网络中断")
            for _ in range(2):
                tab.schedule_timer.timeout.emit()
                tab.wait_for_idle()
            self.assertEqual(scu.store_calls, [first.sop_instance_uid, second.sop_instance_uid])
            self.assertEqual(self.ctx.images.get(first.sop_instance_uid).status, ImageStatus.UNKNOWN)
            self.assertEqual(self.ctx.images.get(second.sop_instance_uid).status, ImageStatus.SEND_FAILED)
        finally:
            release.set()
            tab.schedule_timer.stop()
            tab.wait_for_idle()
            tab.close()

    def test_config_validation_and_unconfigured_send_is_blocked(self) -> None:
        scu = _FakeScu()
        svc = self._service(scu)
        image, _ = self._seed_image()

        self.assertIsNone(svc.get_config())
        blocked = svc.send_image(image.sop_instance_uid)
        self.assertTrue(blocked.blocked)
        self.assertEqual(blocked.message, NOT_CONFIGURED_MESSAGE)
        self.assertFalse(svc.test_connection().success)
        self.assertEqual(scu.store_calls, [])
        self.assertEqual(svc.list_attempts(image.sop_instance_uid), [])

        for bad, field_hint in (
            ({"port": ""}, "端口"),
            ({"port": "abc"}, "端口"),
            ({"port": "70000"}, "端口"),
            ({"host": "  "}, "主机"),
            ({"called_ae_title": "A" * 17}, "Called AE"),
        ):
            kwargs = {"host": "127.0.0.1", "port": "11112", "calling_ae_title": "ENDO_SCU", "called_ae_title": "PACS"}
            kwargs.update(bad)
            with self.assertRaises(ValueError) as cm:
                svc.save_config(**kwargs)
            self.assertIn(field_hint, str(cm.exception))
        self.assertIsNone(svc.get_config())  # 非法配置不生效

        saved = svc.save_config(host=" 127.0.0.1 ", port="11112", calling_ae_title="ENDO_SCU", called_ae_title="PACS")
        self.assertEqual(saved.host, "127.0.0.1")
        self.assertEqual(svc.get_config().port, 11112)

    def test_echo_single_and_batch_send_to_mock_pacs(self) -> None:
        port, scp_out = self._start_pacs("vl_and_sc")
        svc = self._service()
        self._configure(svc, port)
        img1, frame1 = self._seed_image()
        img2, _ = self._seed_image()
        img3, _ = self._seed_image()

        echo = svc.test_connection()
        self.assertTrue(echo.success, echo.message)
        self.assertIn("不代表该 SOP Class 已被接受", echo.message)

        single = svc.send_image(img1.sop_instance_uid)
        self.assertTrue(single.accepted, single.message)
        self.assertEqual(single.dicom_status, "0x0000")
        self.assertEqual(single.message, PROTOCOL_SUCCESS_MESSAGE)
        stored = self.ctx.images.get(img1.sop_instance_uid)
        self.assertTrue(stored.sent)
        self.assertEqual(stored.status, ImageStatus.SENT)

        received = scp_out / self.patient.patient_id / self.exam.study_instance_uid / f"{img1.sop_instance_uid}.dcm"
        ds = pydicom.dcmread(str(received))
        self.assertEqual(str(ds.SOPClassUID), VL_ENDOSCOPIC_IMAGE_STORAGE)
        self.assertEqual(ds.PixelData, frame1.rgb_bytes)

        progress: list[tuple[int, int]] = []
        summary = svc.send_batch(
            [img1.sop_instance_uid, img2.sop_instance_uid, img3.sop_instance_uid],
            progress=lambda done, total, _r: progress.append((done, total)),
        )
        self.assertEqual(summary.success_count, 2)
        self.assertEqual(summary.blocked_count, 1)  # img1 已发送过，跳过
        self.assertEqual(summary.summary_text(), "2 成功 0 失败 1 未发送（已拦截）")
        self.assertEqual(progress, [(1, 3), (2, 3), (3, 3)])
        self.assertEqual(len(svc.list_attempts(img1.sop_instance_uid)), 1)
        self.assertTrue(all(self.ctx.images.get(i.sop_instance_uid).sent for i in (img2, img3)))

        # 日志里不写患者姓名
        self.assertFalse(any("传输测试" in log.summary for log in self.ctx.audits.list_recent(50)))

    def test_reject_then_retry_keeps_history_and_original_file(self) -> None:
        image, _ = self._seed_image()
        original_bytes = Path(image.file_path).read_bytes()
        svc = self._service()

        reject_port, _ = self._start_pacs("reject")
        self._configure(svc, reject_port)
        failed = svc.send_image(image.sop_instance_uid)
        self.assertEqual(failed.result, TransferResult.FAILED)
        self.assertEqual(failed.dicom_status, "0x0110")
        self.assertNotIn("成功", failed.message)
        after_fail = self.ctx.images.get(image.sop_instance_uid)
        self.assertFalse(after_fail.sent)
        self.assertEqual(after_fail.status, ImageStatus.SEND_FAILED)

        ok_port, _ = self._start_pacs("vl_and_sc")
        self._configure(svc, ok_port)
        retried = svc.send_image(image.sop_instance_uid)
        self.assertTrue(retried.accepted, retried.message)

        history = svc.list_attempts(image.sop_instance_uid)
        self.assertEqual([a.result for a in history], [TransferResult.FAILED, TransferResult.SUCCESS])
        self.assertEqual([a.target_port for a in history], [reject_port, ok_port])
        self.assertTrue(all(a.finished_at for a in history))
        self.assertEqual(Path(image.file_path).read_bytes(), original_bytes)
        self.assertTrue(self.ctx.images.get(image.sop_instance_uid).sent)

    def test_unreachable_receiver_and_missing_file(self) -> None:
        scu = _CountingScu()
        svc = self._service(scu)
        image, _ = self._seed_image()

        self._configure(svc, _free_port())  # 没有服务在监听
        down = svc.send_image(image.sop_instance_uid)
        self.assertEqual(down.result, TransferResult.FAILED)
        self.assertIn(down.failure_stage, ("connect", "association"))
        self.assertFalse(self.ctx.images.get(image.sop_instance_uid).sent)
        self.assertTrue(Path(image.file_path).is_file())
        self.assertEqual(scu.store_calls, 1)

        Path(image.file_path).unlink()
        missing = svc.send_image(image.sop_instance_uid)
        self.assertTrue(missing.blocked)
        self.assertIn("本地文件不可用", missing.message)
        self.assertEqual(scu.store_calls, 1)  # 没有发起网络请求
        self.assertEqual(len(svc.list_attempts(image.sop_instance_uid)), 1)
        self.assertEqual(self.ctx.images.get(image.sop_instance_uid).status, ImageStatus.FILE_MISSING)

    def test_sc_only_receiver_falls_back_to_secondary_capture(self) -> None:
        port, scp_out = self._start_pacs("sc_only")
        svc = self._service()
        self._configure(svc, port)
        with_raw, frame_raw = self._seed_image(with_raw_png=True)
        without_raw, frame_plain = self._seed_image()
        original_bytes = Path(with_raw.file_path).read_bytes()

        first = svc.send_image(with_raw.sop_instance_uid)
        self.assertEqual(first.failure_stage, "presentation_context")
        self.assertTrue(first.can_fallback_secondary_capture)
        self.assertFalse(self.ctx.images.get(with_raw.sop_instance_uid).sent)

        for image, frame in ((with_raw, frame_raw), (without_raw, frame_plain)):
            result = svc.send_as_secondary_capture(image.sop_instance_uid)
            self.assertTrue(result.accepted, result.message)
            self.assertFalse(result.can_fallback_secondary_capture)
            self.assertNotEqual(result.fallback_sop_instance_uid, image.sop_instance_uid)
            self.assertIn("降级为 Secondary Capture", result.message)
            self.assertTrue(self.ctx.images.get(image.sop_instance_uid).sent)

            last = svc.list_attempts(image.sop_instance_uid)[-1]
            self.assertEqual(last.sop_class_uid, SECONDARY_CAPTURE_IMAGE_STORAGE)
            self.assertIn(result.fallback_sop_instance_uid, last.message)

            received = scp_out / self.patient.patient_id / self.exam.study_instance_uid / f"{result.fallback_sop_instance_uid}.dcm"
            ds = pydicom.dcmread(str(received))
            self.assertEqual(str(ds.SOPClassUID), SECONDARY_CAPTURE_IMAGE_STORAGE)
            self.assertEqual(str(ds.PatientID), self.patient.patient_id)
            self.assertEqual(ds.PixelData, frame.rgb_bytes)  # 像素和原图一致

        self.assertEqual(Path(with_raw.file_path).read_bytes(), original_bytes)
        # 降级文件不在 DICOM 主目录，不会被一致性体检当成孤儿文件
        self.assertEqual(self.ctx.image_index_service.run_consistency_check().orphan_files, [])

    def test_mixed_batch_unknown_and_unexpected_errors(self) -> None:
        images = [self._seed_image()[0] for _ in range(4)]
        ok, rejected, unknown, broken = (i.sop_instance_uid for i in images)
        scu = _FakeScu(
            {
                rejected: TransferOutcome(result=TransferResult.FAILED, dicom_status="0x0110", failure_stage="response", message="对端处理失败"),
                unknown: TransferOutcome(result=TransferResult.UNKNOWN, failure_stage="c_store", message="C-STORE 发送过程中中断，状态待确认"),
                broken: RuntimeError("模拟依赖缺失"),
            }
        )
        svc = self._service(scu)
        svc.save_config(host="127.0.0.1", port=11112, calling_ae_title="ENDO_SCU", called_ae_title="PACS")

        summary = svc.send_batch([ok, rejected, unknown, broken])
        self.assertEqual(summary.summary_text(), "1 成功 2 失败 1 待确认")
        expected = {
            ok: ImageStatus.SENT,
            rejected: ImageStatus.SEND_FAILED,
            unknown: ImageStatus.UNKNOWN,
            broken: ImageStatus.SEND_FAILED,
        }
        for uid, status in expected.items():
            self.assertEqual(self.ctx.images.get(uid).status, status, uid)
            attempt = svc.list_attempts(uid)[-1]
            self.assertNotEqual(attempt.result, TransferResult.SENDING)  # 不会停在发送中
        self.assertFalse(self.ctx.images.get(unknown).sent)

        # 已成功的图像被要求重发但失败：仍保持 sent=1 / SENT
        scu.outcomes[ok] = TransferOutcome(result=TransferResult.FAILED, failure_stage="association", message="x")
        svc.send_image(ok, allow_resend=True)
        again = self.ctx.images.get(ok)
        self.assertTrue(again.sent)
        self.assertEqual(again.status, ImageStatus.SENT)

        # 停止请求：发完当前张后不再继续
        fresh = [self._seed_image()[0].sop_instance_uid for _ in range(3)]
        calls_before = len(scu.store_calls)
        stopped = svc.send_batch(fresh, should_stop=lambda: len(scu.store_calls) > calls_before)
        self.assertTrue(stopped.cancelled)
        self.assertEqual(len(stopped.results), 1)

    def test_png_decoder_handles_all_filter_types(self) -> None:
        frame = MockDeviceAdapter(width=23, height=11)
        frame.connect()
        rgb = frame.read_frame().rgb_bytes
        frame.disconnect()
        width, height, decoded = decode_rgb_png(_encode_png(rgb, 23, 11))
        self.assertEqual((width, height), (23, 11))
        self.assertEqual(decoded, rgb)
        with self.assertRaises(ValueError):
            decode_rgb_png(b"not a png")

    # ---------- 界面 ----------

    def test_transfer_tab_end_to_end_with_worker_thread(self) -> None:
        port, _ = self._start_pacs("sc_only")
        svc = self._service()
        img1, _ = self._seed_image()
        img2, _ = self._seed_image()

        tab = TransferTab(svc, self.ctx.session)
        completed: list[str] = []
        tab.transfer_completed.connect(completed.append)
        asked: list[int] = []
        tab.confirm_fallback = lambda n: asked.append(n) or True
        try:
            self.assertIn("未配置", tab.target_label.text())
            self.assertEqual(tab.image_table.rowCount(), 2)  # 当前检查的 2 张未发送图像

            tab.check_all_btn.click()
            tab.send_selected_btn.click()
            self.assertIn("尚未配置接收端", tab.feedback_label.text())
            self.assertFalse(tab.is_busy)

            self.assertTrue(tab.host_input.parentWidget().isHidden())
            tab.settings_btn.click()
            self.assertFalse(tab.host_input.parentWidget().isHidden())
            tab.host_input.setText("127.0.0.1")
            tab.port_input.setText("")
            tab.called_ae_input.setText("MOCK_PACS")
            tab.save_config_btn.click()
            self.assertIn("端口", tab.feedback_label.text())
            self.assertIn("未配置", tab.target_label.text())

            tab.port_input.setText(str(port))
            tab.save_config_btn.click()
            self.assertIn(f"127.0.0.1:{port}", tab.target_label.text())

            tab.echo_btn.click()
            tab.wait_for_idle()
            self.assertIn("C-ECHO 成功", tab.feedback_label.text())

            # sc_only：VL 被拒 -> 询问一次降级 -> 两张都以 Secondary Capture 成功
            # （之前的全选勾选在配置、刷新后仍保留）
            self.assertEqual(len(tab._checked_uids()), 2)
            tab.send_selected_btn.click()
            self.assertTrue(tab.is_busy)
            self.assertFalse(tab.send_selected_btn.isEnabled())
            tab.wait_for_idle()

            self.assertEqual(asked, [2])
            self.assertIn("降级发送完成：2 成功 0 失败", tab.feedback_label.text())
            self.assertEqual(sorted(completed), sorted([img1.sop_instance_uid, img2.sop_instance_uid] * 2))
            self.assertTrue(all(self.ctx.images.get(i.sop_instance_uid).sent for i in (img1, img2)))
            self.assertEqual(tab.image_table.rowCount(), 0)  # 只看未发送 -> 已清空

            tab.only_unsent_cb.setChecked(False)
            self.assertEqual(tab.image_table.rowCount(), 2)
            tab.image_table.selectRow(0)
            self.assertEqual(tab.history_table.rowCount(), 2)
            self.assertEqual(tab.history_table.item(0, 4).text(), "Secondary Capture")  # 最新在上
            self.assertEqual(tab.history_table.item(1, 5).text(), "失败")
            self.assertTrue(tab.send_selected_btn.isEnabled())
        finally:
            tab.wait_for_idle()
            tab.close()


if __name__ == "__main__":
    unittest.main()
