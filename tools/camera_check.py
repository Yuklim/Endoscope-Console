#!/usr/bin/env python3
"""真机联调前的摄像头自检工具（不启动界面，不写数据库）。

用法（在项目根目录）：
  PYTHONPATH=src .venv/bin/python tools/camera_check.py                 # 列设备 + 测 HD WebCam 5 秒
  PYTHONPATH=src .venv/bin/python tools/camera_check.py --seconds 10    # 测更久
  PYTHONPATH=src .venv/bin/python tools/camera_check.py --index 1       # 强制测某个下标（名称不符时排查用）
  PYTHONPATH=src .venv/bin/python tools/camera_check.py --unplug-test   # 持续读帧，期间拔线，测断开检测耗时

检查内容：
  1. macOS 摄像头权限状态；
  2. 按 OpenCV 下标顺序列出所有摄像头（名称、VID/PID），标出程序会选中的内窥镜；
  3. 核对实际 VID/PID 与 config.py 中的配置是否一致；
  4. 打开设备连续读帧：实际分辨率、平均帧率、读帧失败次数，并保存一张快照；
  5. （可选）拔线测试：从最后一帧到报错的耗时，对照 PRD「2 秒内报断开」。
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from endoscope_console.capture.device_adapter import DeviceInfo  # noqa: E402
from endoscope_console.capture.uvc_adapter import (  # noqa: E402
    UvcDeviceAdapter,
    UvcDeviceError,
    enumerate_macos_cameras,
    macos_camera_authorization,
    match_target_device,
)
from endoscope_console.config import (  # noqa: E402
    DEFAULT_CAMERA_NAME,
    DEFAULT_CAMERA_PID,
    DEFAULT_CAMERA_VID,
    DEFAULT_FRAME_HEIGHT,
    DEFAULT_FRAME_WIDTH,
    PREVIEW_TIMEOUT_SECONDS,
)

OK, WARN, FAIL = "[通过]", "[注意]", "[失败]"


def _fmt_id(value: int | None) -> str:
    return "-" if value is None else f"{value} (0x{value:04X})"


def list_devices() -> tuple[list[DeviceInfo], DeviceInfo | None]:
    print(f"Python {sys.version.split()[0]}，平台 {sys.platform}")
    try:
        import cv2

        print(f"OpenCV {cv2.__version__}")
    except ImportError:
        print(f"{FAIL} 未安装 opencv-python：pip install -r requirements.txt")
        raise SystemExit(2)

    auth = macos_camera_authorization()
    if auth is None and sys.platform == "darwin":
        print(f"{FAIL} 无法查询摄像头（缺少 pyobjc-framework-AVFoundation）：pip install -r requirements.txt")
        raise SystemExit(2)
    if auth is not None:
        mark = OK if auth == "authorized" else FAIL
        print(f"{mark} macOS 摄像头权限：{auth}")
        if auth != "authorized":
            print("      → 系统设置 → 隐私与安全性 → 摄像头，打开当前终端的开关后重开终端再运行")

    adapter = UvcDeviceAdapter()
    devices = enumerate_macos_cameras() if sys.platform == "darwin" else adapter.discover_devices()
    devices = devices or []
    target = match_target_device(devices)

    print(f"\n按 OpenCV 下标列出的摄像头（共 {len(devices)} 个）：")
    for d in devices:
        flag = "  ← 程序会选这个" if target is not None and d.device_index == target.device_index else ""
        print(f"  [{d.device_index}] {d.name}   VID={_fmt_id(d.vid)}  PID={_fmt_id(d.pid)}{flag}")

    if target is None:
        print(f"\n{FAIL} 没找到名为「{DEFAULT_CAMERA_NAME}」或 VID/PID 匹配的设备。检查 USB 线、转接头，重新插拔后再运行。")
        return devices, None

    print(f"\n{OK} 找到内窥镜：[{target.device_index}] {target.name}")
    if target.vid is None:
        print(f"{WARN} 读不到 VID/PID，只能靠名称匹配")
    else:
        same = target.vid == DEFAULT_CAMERA_VID and target.pid == DEFAULT_CAMERA_PID
        if same:
            print(f"{OK} VID/PID 与 config.py 一致")
        else:
            print(
                f"{WARN} 实际 VID/PID = {_fmt_id(target.vid)} / {_fmt_id(target.pid)}，"
                f"config.py 里是 {_fmt_id(DEFAULT_CAMERA_VID)} / {_fmt_id(DEFAULT_CAMERA_PID)}。"
                "名称能匹配时不影响使用，但应把 config.py 和设备说明文档改成实际值"
            )
    return devices, target


def stream_test(device: DeviceInfo, seconds: float, out_dir: Path) -> bool:
    adapter = UvcDeviceAdapter()
    print(f"\n打开 [{device.device_index}] {device.name}，连续读帧 {seconds:g} 秒……")
    try:
        adapter.connect(device)
    except UvcDeviceError as exc:
        print(f"{FAIL} 连接失败（{exc.reason}）：{exc}")
        return False

    frames, errors, first, sizes = 0, 0, None, set()
    start = time.monotonic()
    try:
        while time.monotonic() - start < seconds:
            try:
                frame = adapter.read_frame()
            except RuntimeError as exc:
                errors += 1
                print(f"{FAIL} 读帧失败：{exc}")
                break
            frames += 1
            sizes.add((frame.width, frame.height))
            if first is None:
                first = frame
    finally:
        adapter.disconnect()
    elapsed = time.monotonic() - start

    fps = frames / elapsed if elapsed > 0 else 0.0
    print(f"  读到 {frames} 帧，用时 {elapsed:.1f} 秒，平均 {fps:.1f} fps，失败 {errors} 次")
    print(f"{OK if fps >= 15 else FAIL} 帧率 {'≥' if fps >= 15 else '<'} 15 fps（PRD 验收线）")
    expected = (DEFAULT_FRAME_WIDTH, DEFAULT_FRAME_HEIGHT)
    if sizes == {expected}:
        print(f"{OK} 输出尺寸 {expected[0]}×{expected[1]}")
    else:
        print(f"{WARN} 输出尺寸 {sorted(sizes)}，期望 {expected[0]}×{expected[1]}")

    if first is not None:
        import cv2
        import numpy as np

        out_dir.mkdir(parents=True, exist_ok=True)
        rgb = np.frombuffer(first.rgb_bytes, dtype=np.uint8).reshape(first.height, first.width, 3)
        snap = out_dir / f"snapshot_index{device.device_index}_{time.strftime('%H%M%S')}.png"
        cv2.imwrite(str(snap), cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
        mean = float(rgb.mean())
        print(f"  快照已保存：{snap}（平均亮度 {mean:.0f}/255）")
        if mean < 8:
            print(f"{WARN} 画面几乎全黑：确认内窥镜灯是否打开、镜头前是否有遮挡")
        print("  请打开快照确认确实是内窥镜画面，而不是电脑自带摄像头")
    return errors == 0 and frames > 0


def unplug_test(device: DeviceInfo, max_seconds: float) -> None:
    adapter = UvcDeviceAdapter()
    try:
        adapter.connect(device)
    except UvcDeviceError as exc:
        print(f"{FAIL} 连接失败（{exc.reason}）：{exc}")
        return
    print(f"\n拔线测试：现在开始读帧，请在 {max_seconds:g} 秒内拔掉内窥镜 USB 线……")
    last_ok = time.monotonic()
    start = last_ok
    try:
        while time.monotonic() - start < max_seconds:
            try:
                adapter.read_frame()
                last_ok = time.monotonic()
            except RuntimeError as exc:
                gap = time.monotonic() - last_ok
                mark = OK if gap <= PREVIEW_TIMEOUT_SECONDS else FAIL
                print(f"{mark} 最后一帧之后 {gap:.2f} 秒报出断开（要求 ≤ {PREVIEW_TIMEOUT_SECONDS:g} 秒）：{exc}")
                return
        print(f"{WARN} {max_seconds:g} 秒内没有检测到断开（没拔线？）")
    finally:
        adapter.disconnect()


def main() -> int:
    parser = argparse.ArgumentParser(description="内窥镜摄像头自检")
    parser.add_argument("--seconds", type=float, default=5.0, help="连续读帧时长（默认 5 秒）")
    parser.add_argument("--index", type=int, default=None, help="强制测试某个 OpenCV 下标")
    parser.add_argument("--unplug-test", action="store_true", help="持续读帧并在期间拔线，测断开检测耗时")
    parser.add_argument("--out", default="camera_check_output", help="快照保存目录")
    args = parser.parse_args()

    devices, target = list_devices()
    if args.index is not None:
        picked = next((d for d in devices if d.device_index == args.index), None)
        target = picked or DeviceInfo(name=f"下标 {args.index}", device_index=args.index)
        print(f"\n按 --index 强制测试 [{args.index}] {target.name}")
    if target is None:
        return 1
    ok = stream_test(target, args.seconds, Path(args.out))
    if args.unplug_test:
        unplug_test(target, 60.0)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
