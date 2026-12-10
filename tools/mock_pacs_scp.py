#!/usr/bin/env python3
"""本地模拟 PACS 服务器（DICOM SCP），用于在 B 组就绪前自测任务三。

示例用法：
  PYTHONPATH=src python3 tools/mock_pacs_scp.py
  PYTHONPATH=src python3 tools/mock_pacs_scp.py --host 127.0.0.1 --port 11112 --ae MOCK_PACS
  PYTHONPATH=src python3 tools/mock_pacs_scp.py --mode sc_only
  PYTHONPATH=src python3 tools/mock_pacs_scp.py --mode reject
  PYTHONPATH=src python3 tools/mock_pacs_scp.py --strict-ae      # Called AE 不对就拒绝关联

接收端通信日志（与本软件发送端同一格式）同时打印到控制台并写入 --log-dir（默认 mock_pacs_logs/），
可与软件「任务三 → DICOM 通信日志」对照排查。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 允许直接 `python3 tools/mock_pacs_scp.py` 运行
_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from endoscope_console.dicom.contract import (
    REQUIRED_TRANSFER_SYNTAXES,
    SECONDARY_CAPTURE_IMAGE_STORAGE,
    VERIFICATION_SOP_CLASS,
    VL_ENDOSCOPIC_IMAGE_STORAGE,
)


def start_mock_pacs(
    *,
    host: str = "127.0.0.1",
    port: int = 11112,
    ae_title: str = "MOCK_PACS",
    out_dir: str | Path = "mock_pacs_received",
    mode: str = "vl_and_sc",
    block: bool = True,
    log_dir: str | Path | None = None,
    echo_log: bool = False,
    strict_ae: bool = False,
):
    """启动本地 DICOM SCP（block=False 时返回 ThreadedAssociationServer 供自动化测试使用）。

    ``log_dir`` 给定时按 SCP 视角写 DICOM 通信日志；``echo_log`` 同时打印到控制台；
    ``strict_ae`` 为 True 时 Called AE 与 ``ae_title`` 不一致就拒绝关联（模拟医院 PACS 的白名单/AE 校验）。
    """
    try:
        from pynetdicom import AE, evt
    except ImportError as exc:
        raise RuntimeError(
            "运行 Mock PACS 需要先安装 pynetdicom：`pip install -r requirements.txt`"
        ) from exc

    save_root = Path(out_dir)
    save_root.mkdir(parents=True, exist_ok=True)

    ae = AE(ae_title=ae_title)
    ae.require_called_aet = strict_ae
    ae.add_supported_context(VERIFICATION_SOP_CLASS, list(REQUIRED_TRANSFER_SYNTAXES))

    if mode in ("vl_and_sc", "reject"):
        ae.add_supported_context(
            VL_ENDOSCOPIC_IMAGE_STORAGE, list(REQUIRED_TRANSFER_SYNTAXES)
        )
        ae.add_supported_context(
            SECONDARY_CAPTURE_IMAGE_STORAGE, list(REQUIRED_TRANSFER_SYNTAXES)
        )
    elif mode == "sc_only":
        ae.add_supported_context(
            SECONDARY_CAPTURE_IMAGE_STORAGE, list(REQUIRED_TRANSFER_SYNTAXES)
        )
    else:
        raise ValueError(f"不支持的运行模式: {mode}")

    def handle_echo(event) -> int:
        calling = event.assoc.requestor.ae_title
        print(f"[MOCK_PACS] C-ECHO from {calling} -> 0x0000 Success")
        return 0x0000

    def handle_store(event) -> int:
        if mode == "reject":
            print("[MOCK_PACS] C-STORE -> 0x0110 Processing Failure (模拟对端拒绝)")
            return 0x0110

        ds = event.dataset
        ds.file_meta = event.file_meta
        patient_id = str(getattr(ds, "PatientID", "UNKNOWN_PATIENT"))
        study_uid = str(getattr(ds, "StudyInstanceUID", "UNKNOWN_STUDY"))
        sop_uid = str(getattr(ds, "SOPInstanceUID", "UNKNOWN_SOP"))

        target_dir = save_root / patient_id / study_uid
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = target_dir / f"{sop_uid}.dcm"
        ds.save_as(str(out_path), write_like_original=False)
        print(
            f"[MOCK_PACS] C-STORE 接收成功 -> PatientID={patient_id}, "
            f"SOP={sop_uid}, saved={out_path}"
        )
        return 0x0000

    handlers = [
        (evt.EVT_C_ECHO, handle_echo),
        (evt.EVT_C_STORE, handle_store),
    ]
    if log_dir is not None:
        from endoscope_console.transfer.comm_log import DicomCommLog

        comm_log = DicomCommLog(log_dir, echo=print if echo_log else None)
        handlers += comm_log.scp_handlers()

    print(
        f"[MOCK_PACS] 启动监听 {host}:{port} | AE={ae_title} | mode={mode} | out={save_root.resolve()}"
        + (f" | 通信日志={Path(log_dir).resolve()}" if log_dir is not None else "")
        + (" | 严格校验 Called AE" if strict_ae else "")
    )
    return ae.start_server((host, port), block=block, evt_handlers=handlers)


def main() -> None:
    parser = argparse.ArgumentParser(description="内窥镜 Console 本地模拟 PACS SCP")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=11112, help="监听端口（默认 11112）")
    parser.add_argument("--ae", default="MOCK_PACS", help="SCP AE Title（默认 MOCK_PACS）")
    parser.add_argument(
        "--out-dir", default="mock_pacs_received", help="接收到的 DICOM 保存目录"
    )
    parser.add_argument(
        "--mode",
        choices=("vl_and_sc", "sc_only", "reject"),
        default="vl_and_sc",
        help="vl_and_sc=全支持 | sc_only=仅支持Secondary Capture | reject=模拟0x0110失败",
    )
    parser.add_argument(
        "--log-dir", default="mock_pacs_logs", help="接收端 DICOM 通信日志目录（默认 mock_pacs_logs）"
    )
    parser.add_argument("--no-log", action="store_true", help="不写通信日志")
    parser.add_argument(
        "--strict-ae", action="store_true", help="Called AE 与 --ae 不一致时拒绝关联"
    )
    args = parser.parse_args()

    try:
        start_mock_pacs(
            host=args.host,
            port=args.port,
            ae_title=args.ae,
            out_dir=args.out_dir,
            mode=args.mode,
            block=True,
            log_dir=None if args.no_log else args.log_dir,
            echo_log=not args.no_log,
            strict_ae=args.strict_ae,
        )
    except KeyboardInterrupt:
        print("\n[MOCK_PACS] 已停止。")


if __name__ == "__main__":
    main()
