#!/usr/bin/env python3
"""便捷启动脚本：`.venv/bin/python run.py` 即可打开内窥镜采集 Console。

也是 PyInstaller 打包的入口（见 packaging/endoscope_console.spec）。
"""

from __future__ import annotations

import sys
import traceback
from datetime import datetime
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

_FROZEN = getattr(sys, "frozen", False)
_ERROR_LOG_NAME = "错误日志.txt"


def _report_fatal_error(exc_type, exc_value, exc_tb) -> None:
    """打包版没有控制台，出错时把报错写进 exe 旁边的 错误日志.txt 并弹窗提示。"""
    text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    log_path = Path(sys.executable).resolve().parent / _ERROR_LOG_NAME
    try:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"===== {datetime.now().isoformat(timespec='seconds')} =====\n{text}\n")
        where = f"报错信息已写入：\n{log_path}\n\n请把这个文件发给负责同学。"
    except OSError:
        where = "报错信息如下，请截图发给负责同学：\n\n" + text[-1500:]
    message = f"内窥镜采集 Console 出错了。\n\n{exc_type.__name__}: {exc_value}\n\n{where}"
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "内窥镜采集 Console", 0x10)
    elif sys.stderr is not None:
        print(message, file=sys.stderr)


if _FROZEN:
    # 启动阶段和 Qt 槽函数里没接住的异常都会走 sys.excepthook：记日志、弹窗。
    # 换掉默认 hook 后 PyQt5 不再因槽函数异常直接终止程序，界面还能继续用。
    sys.excepthook = _report_fatal_error

from endoscope_console.app import main  # noqa: E402

if __name__ == "__main__":
    if not _FROZEN:
        raise SystemExit(main())
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:
        _report_fatal_error(*sys.exc_info())
        raise SystemExit(1)
