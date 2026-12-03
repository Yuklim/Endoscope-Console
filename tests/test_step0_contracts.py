"""第 0 步核心契约验证测试（兼容 unittest 与 pytest）。"""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

from endoscope_console.capture.device_adapter import MockDeviceAdapter
from endoscope_console.capture.image_processing import (
    adjust_brightness_contrast_bytes,
    validate_adjustment_params,
)
from endoscope_console.config import (
    PROTOCOL_SUCCESS_MESSAGE,
    generate_dicom_uid,
)
from endoscope_console.dicom.contract import (
    EXPLICIT_VR_LITTLE_ENDIAN,
    SECONDARY_CAPTURE_IMAGE_STORAGE,
    VL_ENDOSCOPIC_IMAGE_STORAGE,
    build_dicom_tag_plan,
    interpret_c_store_status,
)
from endoscope_console.models.domain import (
    EndoscopicExam,
    ImageInstance,
    TransferAttempt,
    TransferConfig,
)
from endoscope_console.models.enums import (
    DeviceState,
    ImageStatus,
    SopClassProfile,
    TransferResult,
)
from endoscope_console.state.session import ExamSession
from endoscope_console.storage.database import Database
from endoscope_console.storage.local_storage import LocalStorage
from endoscope_console.storage.repositories import (
    AuditRepository,
    ExamRepository,
    ImageRepository,
    PatientRepository,
    TransferAttemptRepository,
    TransferConfigRepository,
)

HAS_PYDICOM = importlib.util.find_spec("pydicom") is not None
HAS_PYNETDICOM = importlib.util.find_spec("pynetdicom") is not None


class Step0ContractsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.db = Database(self.root / "test.db")
        self.db.initialize()
        self.patients = PatientRepository(self.db)
        self.exams = ExamRepository(self.db)
        self.images = ImageRepository(self.db)
        self.configs = TransferConfigRepository(self.db)
        self.attempts = TransferAttemptRepository(self.db)
        self.audits = AuditRepository(self.db)
        self.storage = LocalStorage(self.root / "dicom")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    # ---------- 任务一：患者/检查录入与内存 EndoscopicExam 契约 ----------

    def test_patient_exam_and_in_memory_session_contract(self) -> None:
        with self.assertRaises(ValueError):
            self.patients.create(name="   ")

        p1 = self.patients.create(name="测试患者甲", sex="M", birth_date="1990-05-12")
        self.assertEqual(p1.patient_id, "P000001")
        self.assertEqual(p1.birth_date, "19900512")

        # 显式指定重复 ID 不得覆盖既有记录
        with self.assertRaises(ValueError):
            self.patients.create(name="覆盖者", patient_id="P000001")
        self.assertEqual(self.patients.get("P000001").name, "测试患者甲")

        # 不存在的患者禁止建检查
        with self.assertRaises(ValueError):
            self.exams.create(patient_id="P999999")

        exam = self.exams.create(
            patient_id=p1.patient_id,
            exam_type="电子胃镜",
            body_part="STOMACH",
            operator_name="技师A",
        )
        self.assertNotEqual(exam.exam_id, exam.study_instance_uid)
        self.assertTrue(exam.study_instance_uid.startswith("2.25."))

        endo_exam = self.exams.get_endoscopic_exam(exam.exam_id)
        self.assertIsNotNone(endo_exam)
        assert endo_exam is not None

        session = ExamSession()
        with self.assertRaises(RuntimeError):
            session.require_confirmed_exam()

        observed: list[EndoscopicExam | None] = []
        session.subscribe(observed.append)
        session.set_active_exam(endo_exam)
        self.assertFalse(session.is_confirmed)
        with self.assertRaises(RuntimeError):
            session.require_confirmed_exam()

        session.confirm_active_exam()
        active = session.require_confirmed_exam()
        self.assertEqual(active.patient_id, p1.patient_id)
        self.assertEqual(active.patient_name, "测试患者甲")
        self.assertEqual(active.exam_id, exam.exam_id)
        self.assertEqual(len(observed), 2)

    # ---------- 任务二：模拟采集、亮度对比度、原子落盘与图像入库契约 ----------

    def test_mock_capture_adjustment_atomic_storage_and_image_repo(self) -> None:
        adapter = MockDeviceAdapter(width=32, height=32)
        devices = adapter.discover_devices()
        self.assertEqual(len(devices), 1)
        adapter.connect(devices[0])
        self.assertEqual(adapter.state, DeviceState.PREVIEWING)

        frame = adapter.read_frame()
        self.assertEqual(len(frame.rgb_bytes), 32 * 32 * 3)

        # 软件亮度/对比度
        brighter = adjust_brightness_contrast_bytes(frame.rgb_bytes, brightness=20, contrast=10)
        self.assertEqual(len(brighter), len(frame.rgb_bytes))
        self.assertNotEqual(brighter, frame.rgb_bytes)
        with self.assertRaises(ValueError):
            validate_adjustment_params(150, 0)

        # 断开后禁止取帧
        adapter.set_simulate_disconnect(True)
        with self.assertRaises(RuntimeError):
            adapter.read_frame()

        # 原子写入：校验失败不得留下目标文件或临时文件
        p = self.patients.create(name="测试患者乙")
        e = self.exams.create(patient_id=p.patient_id)
        sop_uid = generate_dicom_uid()
        dcm_path = self.storage.build_dicom_path(p.patient_id, e.exam_id, sop_uid)

        def _bad_validator(_: Path) -> None:
            raise ValueError("模拟校验失败")

        with self.assertRaises(ValueError):
            self.storage.write_atomic(
                dcm_path,
                lambda tmp: tmp.write_bytes(b"mock-dicom"),
                validator=_bad_validator,
            )
        self.assertFalse(dcm_path.exists())
        self.assertFalse(dcm_path.with_suffix(".dcm.tmp").exists())

        # 正常落盘并写 SQLite 索引（初始 sent=False）
        saved = self.storage.write_atomic(dcm_path, lambda tmp: tmp.write_bytes(b"DICM-TEST"))
        self.assertTrue(self.storage.verify_readable(saved))

        img = self.images.create(
            ImageInstance(
                sop_instance_uid=sop_uid,
                exam_id=e.exam_id,
                patient_id=p.patient_id,
                series_instance_uid=e.series_instance_uid,
                instance_number=self.images.next_instance_number(e.exam_id),
                sop_class_uid=VL_ENDOSCOPIC_IMAGE_STORAGE,
                transfer_syntax_uid=EXPLICIT_VR_LITTLE_ENDIAN,
                file_path=str(saved),
            )
        )
        self.assertFalse(img.sent)
        unsent = self.images.list_unsent(e.exam_id)
        self.assertEqual(len(unsent), 1)
        self.assertEqual(Path(unsent[0].file_path), saved)

        # 孤儿文件检测
        orphan = self.storage.build_dicom_path(p.patient_id, e.exam_id, "2.25.99999")
        self.storage.write_atomic(orphan, lambda tmp: tmp.write_bytes(b"orphan"))
        found_orphans = self.storage.find_orphan_files(self.images.list_all_file_paths())
        self.assertEqual(found_orphans, [orphan])

    # ---------- 任务三：配置校验、状态码语义、重试不覆盖与 sent 置位契约 ----------

    def test_transfer_config_status_and_retry_history_contract(self) -> None:
        with self.assertRaises(ValueError):
            TransferConfig(
                host="127.0.0.1", port=70000, calling_ae_title="ENDO_SCU", called_ae_title="PACS"
            ).validate()
        with self.assertRaises(ValueError):
            TransferConfig(
                host="127.0.0.1",
                port=11112,
                calling_ae_title="AE_TOO_LONG_123456789",
                called_ae_title="PACS",
            ).validate()

        cfg = self.configs.save_active(
            TransferConfig(
                host="127.0.0.1",
                port=11112,
                calling_ae_title="ENDO_SCU",
                called_ae_title="MOCK_PACS",
            )
        )
        self.assertEqual(self.configs.get_active().called_ae_title, "MOCK_PACS")

        res_ok, code_ok, msg_ok = interpret_c_store_status(0x0000)
        self.assertEqual(res_ok, TransferResult.SUCCESS)
        self.assertEqual(code_ok, "0x0000")
        self.assertEqual(msg_ok, PROTOCOL_SUCCESS_MESSAGE)

        res_fail, code_fail, _ = interpret_c_store_status(0x0110)
        self.assertEqual(res_fail, TransferResult.FAILED)
        self.assertEqual(code_fail, "0x0110")

        res_unk, _, _ = interpret_c_store_status(None)
        self.assertEqual(res_unk, TransferResult.UNKNOWN)

        # 准备一条图像记录，模拟先失败后重试成功
        p = self.patients.create(name="测试患者丙")
        e = self.exams.create(patient_id=p.patient_id)
        sop_uid = generate_dicom_uid()
        dcm_path = self.storage.build_dicom_path(p.patient_id, e.exam_id, sop_uid)
        self.storage.write_atomic(dcm_path, lambda tmp: tmp.write_bytes(b"DICM"))
        self.images.create(
            ImageInstance(
                sop_instance_uid=sop_uid,
                exam_id=e.exam_id,
                patient_id=p.patient_id,
                series_instance_uid=e.series_instance_uid,
                instance_number=1,
                sop_class_uid=VL_ENDOSCOPIC_IMAGE_STORAGE,
                transfer_syntax_uid=EXPLICIT_VR_LITTLE_ENDIAN,
                file_path=str(dcm_path),
            )
        )

        # 第一次失败：sent 保持 False
        a1 = self.attempts.create(
            TransferAttempt(
                sop_instance_uid=sop_uid,
                config_id=cfg.config_id,
                target_host=cfg.host,
                target_port=cfg.port,
                calling_ae_title=cfg.calling_ae_title,
                called_ae_title=cfg.called_ae_title,
                sop_class_uid=VL_ENDOSCOPIC_IMAGE_STORAGE,
            )
        )
        self.attempts.finish(
            a1.attempt_id,
            result=TransferResult.FAILED,
            dicom_status="0x0110",
            failure_stage="response",
            message="模拟失败",
        )
        self.images.update_status(sop_uid, ImageStatus.SEND_FAILED, sent=False)
        self.assertFalse(self.images.get(sop_uid).sent)

        # 第二次重试成功：新增记录且 sent 置 True
        a2 = self.attempts.create(
            TransferAttempt(
                sop_instance_uid=sop_uid,
                config_id=cfg.config_id,
                target_host=cfg.host,
                target_port=cfg.port,
                calling_ae_title=cfg.calling_ae_title,
                called_ae_title=cfg.called_ae_title,
                sop_class_uid=VL_ENDOSCOPIC_IMAGE_STORAGE,
            )
        )
        self.attempts.finish(
            a2.attempt_id,
            result=TransferResult.SUCCESS,
            dicom_status="0x0000",
            transfer_syntax_uid=EXPLICIT_VR_LITTLE_ENDIAN,
            message=PROTOCOL_SUCCESS_MESSAGE,
        )
        self.images.mark_sent(sop_uid)

        self.assertTrue(self.images.get(sop_uid).sent)
        self.assertEqual(len(self.attempts.list_by_image(sop_uid)), 2)

    # ---------- DICOM 标签映射与脱敏日志契约 ----------

    def test_dicom_tag_plan_and_audit_redaction(self) -> None:
        p = self.patients.create(name="张测试", sex="F", birth_date="19880102")
        e = self.exams.create(patient_id=p.patient_id, exam_type="肠镜", body_part="COLON")
        endo_exam = self.exams.get_endoscopic_exam(e.exam_id)
        assert endo_exam is not None

        vl_tags = build_dicom_tag_plan(
            endo_exam,
            sop_instance_uid=generate_dicom_uid(),
            instance_number=1,
            rows=392,
            columns=392,
            captured_at=e.exam_datetime,
            profile=SopClassProfile.VL_ENDOSCOPIC,
        )
        self.assertEqual(vl_tags["SOPClassUID"], VL_ENDOSCOPIC_IMAGE_STORAGE)
        self.assertEqual(vl_tags["Modality"], "ES")
        self.assertEqual(vl_tags["PatientID"], p.patient_id)
        self.assertEqual(vl_tags["StudyInstanceUID"], e.study_instance_uid)

        sc_tags = build_dicom_tag_plan(
            endo_exam,
            sop_instance_uid=generate_dicom_uid(),
            instance_number=2,
            rows=392,
            columns=392,
            captured_at=e.exam_datetime,
            profile=SopClassProfile.SECONDARY_CAPTURE,
        )
        self.assertEqual(sc_tags["SOPClassUID"], SECONDARY_CAPTURE_IMAGE_STORAGE)
        self.assertEqual(sc_tags["ConversionType"], "WSD")

        log = self.audits.record(
            action="CONFIG_UPDATE",
            target_type="TransferConfig",
            target_id="1",
            result="FAIL",
            summary="secret=123456",
        )
        self.assertNotIn("123456", log.summary)

    # ---------- 可选真实 pydicom + pynetdicom 端到端测试 ----------

    @unittest.skipUnless(
        HAS_PYDICOM and HAS_PYNETDICOM,
        "需安装 pydicom 与 pynetdicom 后执行真实编码与本地 Mock PACS 发送测试",
    )
    def test_real_dicom_encode_and_c_store_to_mock_pacs(self) -> None:
        import socket
        import sys
        import pydicom

        tools_dir = Path(__file__).resolve().parents[1] / "tools"
        if str(tools_dir) not in sys.path:
            sys.path.insert(0, str(tools_dir))

        from endoscope_console.dicom.encoder import DicomEncoder
        from endoscope_console.transfer.scu import PynetdicomScu
        from mock_pacs_scp import start_mock_pacs

        def _free_port() -> int:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                return s.getsockname()[1]

        p = self.patients.create(name="联调患者", sex="M", birth_date="19920304")
        e = self.exams.create(
            patient_id=p.patient_id,
            exam_type="电子胃镜",
            body_part="STOMACH",
            operator_name="技师甲",
        )
        endo_exam = self.exams.get_endoscopic_exam(e.exam_id)
        assert endo_exam is not None

        adapter = MockDeviceAdapter(width=64, height=64)
        adapter.connect()
        frame = adapter.read_frame()

        encoder = DicomEncoder()
        encoded_vl = encoder.encode_and_save(
            endo_exam, frame, storage=self.storage, instance_number=1
        )
        scu = PynetdicomScu()

        # 1) 正常模式 vl_and_sc：C-ECHO + VL Endoscopic C-STORE 成功并核对 SCP 侧落盘内容
        port1 = _free_port()
        scp_out1 = self.root / "scp_received_vl"
        server1 = start_mock_pacs(
            host="127.0.0.1",
            port=port1,
            ae_title="MOCK_PACS",
            out_dir=scp_out1,
            mode="vl_and_sc",
            block=False,
        )
        try:
            cfg1 = TransferConfig(
                host="127.0.0.1",
                port=port1,
                calling_ae_title="ENDO_SCU",
                called_ae_title="MOCK_PACS",
            )
            echo = scu.c_echo(cfg1)
            self.assertTrue(echo.success, echo.message)

            outcome = scu.c_store(cfg1, encoded_vl.file_path)
            self.assertTrue(outcome.is_protocol_accepted, outcome.message)
            self.assertEqual(outcome.dicom_status, "0x0000")

            received_path = scp_out1 / p.patient_id / e.study_instance_uid / f"{encoded_vl.sop_instance_uid}.dcm"
            self.assertTrue(received_path.is_file())
            ds_recv = pydicom.dcmread(str(received_path))
            self.assertEqual(str(ds_recv.PatientID), p.patient_id)
            self.assertEqual(str(ds_recv.PatientName), "联调患者")
            self.assertEqual(str(ds_recv.StudyInstanceUID), e.study_instance_uid)
            self.assertEqual(str(ds_recv.SOPClassUID), VL_ENDOSCOPIC_IMAGE_STORAGE)
            self.assertEqual(str(ds_recv.Modality), "ES")
            self.assertEqual(ds_recv.PixelData, frame.rgb_bytes)
        finally:
            server1.shutdown()

        # 2) sc_only 模式：主用 VL 协商失败 -> 提示可降级 -> 重编码为 Secondary Capture 发送成功
        port2 = _free_port()
        scp_out2 = self.root / "scp_received_sc"
        server2 = start_mock_pacs(
            host="127.0.0.1",
            port=port2,
            ae_title="MOCK_SC",
            out_dir=scp_out2,
            mode="sc_only",
            block=False,
        )
        try:
            cfg2 = TransferConfig(
                host="127.0.0.1",
                port=port2,
                calling_ae_title="ENDO_SCU",
                called_ae_title="MOCK_SC",
            )
            vl_fail = scu.c_store(cfg2, encoded_vl.file_path)
            self.assertFalse(vl_fail.is_protocol_accepted)
            self.assertEqual(vl_fail.failure_stage, "presentation_context")
            self.assertTrue(vl_fail.can_fallback_secondary_capture)

            encoded_sc = encoder.encode_and_save(
                endo_exam,
                frame,
                storage=self.storage,
                instance_number=2,
                profile=SopClassProfile.SECONDARY_CAPTURE,
            )
            sc_ok = scu.c_store(cfg2, encoded_sc.file_path)
            self.assertTrue(sc_ok.is_protocol_accepted, sc_ok.message)
            self.assertEqual(sc_ok.dicom_status, "0x0000")
        finally:
            server2.shutdown()

        # 3) reject 模式：对端返回 0x0110，判定失败且保留本地原文件
        port3 = _free_port()
        server3 = start_mock_pacs(
            host="127.0.0.1",
            port=port3,
            ae_title="MOCK_REJ",
            out_dir=self.root / "scp_received_rej",
            mode="reject",
            block=False,
        )
        try:
            cfg3 = TransferConfig(
                host="127.0.0.1",
                port=port3,
                calling_ae_title="ENDO_SCU",
                called_ae_title="MOCK_REJ",
            )
            rej = scu.c_store(cfg3, encoded_vl.file_path)
            self.assertFalse(rej.is_protocol_accepted)
            self.assertEqual(rej.result, TransferResult.FAILED)
            self.assertEqual(rej.dicom_status, "0x0110")
            self.assertTrue(encoded_vl.file_path.is_file())
        finally:
            server3.shutdown()


if __name__ == "__main__":
    unittest.main()
