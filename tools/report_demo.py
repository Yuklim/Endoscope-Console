"""在临时目录测量模拟采集与回环发送，不读取工作站数据。运行见 docs/技术报告.md。"""
from __future__ import annotations

import platform
import socket
import sys
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

import pydicom

from endoscope_console.app import create_app_context
from endoscope_console.capture.device_adapter import MockDeviceAdapter
from mock_pacs_scp import start_mock_pacs


def measure(root: Path, port: int) -> None:
    ctx = create_app_context(db_path=root / "a.db", dicom_dir=root / "dicom")
    svc = ctx.patient_exam_service
    p = svc.create_patient(name="模拟患者甲", sex="F", birth_date="19900101")
    exam = svc.create_exam_and_activate(patient_id=p.patient_id, exam_type="电子胃镜", body_part="STOMACH")
    svc.confirm_current_context()
    ctx.transfer_service.save_config(
        host="127.0.0.1", port=port, calling_ae_title="ENDO_SCU", called_ae_title="MOCK_PACS"
    )
    echo = ctx.transfer_service.test_connection()
    assert echo.success, echo.message
    print("ECHO", echo.dicom_status)
    camera = MockDeviceAdapter()
    camera.connect()
    times = []
    ids = set()
    try:
        for n in range(11):
            pending = ctx.capture_service.capture(camera, brightness=20, contrast=10)
            start = perf_counter()
            img = ctx.capture_service.confirm_capture(pending)
            saved = perf_counter()
            result = ctx.transfer_service.send_image(img.sop_instance_uid)
            sent = perf_counter()
            assert result.dicom_status == "0x0000", result.message
            path = Path(img.file_path)
            local = pydicom.dcmread(path)
            remote = pydicom.dcmread(root / "pacs" / p.patient_id / exam.study_instance_uid / path.name)
            assert local.SOPInstanceUID == remote.SOPInstanceUID == img.sop_instance_uid
            assert local.StudyInstanceUID == remote.StudyInstanceUID == exam.study_instance_uid
            assert local.SeriesInstanceUID == remote.SeriesInstanceUID == exam.series_instance_uid
            assert local.PixelData == remote.PixelData == pending.frame.rgb_bytes
            assert local.SOPInstanceUID not in ids
            ids.add(local.SOPInstanceUID)
            if n == 0:
                print("warm-up", local.Rows, local.Columns, len(local.PixelData), local.SOPClassUID)
                print("study", local.StudyInstanceUID, "series", local.SeriesInstanceUID)
                continue
            times.append(((saved-start)*1000, (sent-saved)*1000, path.stat().st_size))
            print(n, local.SOPInstanceUID, *(round(x, 2) for x in times[-1]))
    finally:
        camera.disconnect()
    for label, values in zip(("save_ms", "send_ms", "file_bytes"), zip(*times)):
        print(label, "min / median / max", *(round(f(values), 2) for f in (min, median, max)))


if __name__ == "__main__":
    print(platform.system(), platform.machine(), sys.version.split()[0])
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = start_mock_pacs(port=port, out_dir=root / "pacs", block=False)
        try:
            measure(root, port)
        finally:
            server.shutdown()
            server.server_close()
