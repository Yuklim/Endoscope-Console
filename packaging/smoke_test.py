#!/usr/bin/env python3
"""打包产物冒烟测试：python packaging/smoke_test.py dist/EndoscopeConsole

1. 把打包好的文件夹复制到带中文和空格的临时路径（模拟用户随手解压的位置）；
2. 主程序：无界面模式启动，建好主窗口后自动退出，检查返回 0、data/ 建在 exe 旁边、没有错误日志；
3. 模拟 PACS：启动后用 C-ECHO 和 C-STORE（中文患者名）各测一次，检查状态 0x0000、文件和日志已落盘。

运行本脚本的 Python 需要装有 pydicom 和 pynetdicom（用来充当发送端）。
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

EXE_SUFFIX = ".exe" if sys.platform == "win32" else ""
VERIFICATION = "1.2.840.10008.1.1"
SECONDARY_CAPTURE = "1.2.840.10008.5.1.4.1.1.7"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_listening(port: int, proc: subprocess.Popen, timeout: float = 60) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"模拟 PACS 提前退出，返回码 {proc.returncode}")
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.5)
    raise RuntimeError("等待模拟 PACS 监听端口超时")


def check_main_app(app_dir: Path) -> None:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", ENDOSCOPE_SMOKE_TEST_SECONDS="3")
    result = subprocess.run(
        [str(app_dir / f"EndoscopeConsole{EXE_SUFFIX}")], cwd=app_dir, env=env, timeout=180
    )
    error_log = app_dir / "错误日志.txt"
    if error_log.exists():
        print(error_log.read_text(encoding="utf-8"))
    assert result.returncode == 0, f"主程序返回码 {result.returncode}"
    assert not error_log.exists(), "主程序写了错误日志"
    assert (app_dir / "data" / "endoscope_console.db").is_file(), "data/ 没有建在 exe 旁边"
    print("[OK] 主程序：窗口建立、依赖库齐全、data/ 位于 exe 旁边")


def _make_dataset():
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    ds = Dataset()
    ds.file_meta = FileMetaDataset()
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.SOPClassUID = SECONDARY_CAPTURE
    ds.SOPInstanceUID = generate_uid()
    ds.file_meta.MediaStorageSOPClassUID = ds.SOPClassUID
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.SpecificCharacterSet = "ISO_IR 192"
    ds.PatientName = "测试^患者"
    ds.PatientID = "P000001"
    ds.Modality = "OT"
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.Rows = ds.Columns = 8
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit = 7
    ds.PixelRepresentation = 0
    ds.PixelData = bytes(range(64))
    return ds


def check_mock_pacs(app_dir: Path) -> None:
    from pynetdicom import AE

    port = _free_port()
    proc = subprocess.Popen(
        [str(app_dir / f"MockPACS{EXE_SUFFIX}"), "--port", str(port)],
        cwd=app_dir,
        env=dict(os.environ, PYTHONUNBUFFERED="1"),
    )
    try:
        _wait_listening(port, proc)
        ae = AE(ae_title="ENDO_SCU")
        ae.add_requested_context(VERIFICATION)
        ae.add_requested_context(SECONDARY_CAPTURE)
        assoc = ae.associate("127.0.0.1", port, ae_title="MOCK_PACS")
        assert assoc.is_established, "无法与模拟 PACS 建立关联"
        echo = assoc.send_c_echo()
        store = assoc.send_c_store(_make_dataset())
        assoc.release()
        assert echo.Status == 0, f"C-ECHO 状态 {echo.Status:#06x}"
        assert store.Status == 0, f"C-STORE 状态 {store.Status:#06x}"
    finally:
        proc.terminate()
        proc.wait(timeout=30)
    received = list((app_dir / "mock_pacs_received").rglob("*.dcm"))
    logs = list((app_dir / "mock_pacs_logs").glob("*.log"))
    assert received, "模拟 PACS 没有保存收到的文件"
    assert logs, "模拟 PACS 没有写通信日志"
    print(f"[OK] 模拟 PACS：C-ECHO / C-STORE 均为 0x0000，收到 {len(received)} 个文件")


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    src = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        app_dir = Path(tmp) / "测试 中文路径" / src.name
        shutil.copytree(src, app_dir, symlinks=True)
        check_main_app(app_dir)
        check_mock_pacs(app_dir)
    print("冒烟测试通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
