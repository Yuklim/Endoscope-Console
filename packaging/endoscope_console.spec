# -*- mode: python ; coding: utf-8 -*-
# PyInstaller 打包配置：在仓库根目录运行 `pyinstaller packaging/endoscope_console.spec`
# 输出 dist/EndoscopeConsole/，里面有两个程序，共用 _internal/ 里的 Python 和依赖：
#   EndoscopeConsole(.exe)  主程序（无控制台窗口）
#   MockPACS(.exe)          本地模拟 PACS（带控制台窗口，显示通信日志）
# 只能在哪个系统上打就出哪个系统的程序；Windows 版由 .github/workflows/build-windows.yml 打。

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent
PKG = ROOT / "src" / "endoscope_console"

datas = [
    (str(PKG / "storage" / "schema.sql"), "endoscope_console/storage"),
    (str(PKG / "ui" / "assets"), "endoscope_console/ui/assets"),
]
# pydicom 的动态插件和字符集/调色板数据由 pyinstaller-hooks-contrib 自带的 hook 收集；
# pynetdicom 没有现成 hook，整包收进来更稳
hiddenimports = collect_submodules("pynetdicom")
excludes = ["tkinter", "pytest", "_pytest", "matplotlib", "IPython"]
# 打包后的程序不读 PYTHONUTF8 等环境变量，只能在这里固定解释器选项：
# 强制 UTF-8 模式——Windows 上输出被重定向（管道、日志）时默认是 cp1252/GBK，打印中文会直接报错
utf8 = [("X utf8=1", None, "OPTION")]

app_a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT / "src")],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=excludes,
)
pacs_a = Analysis(
    [str(ROOT / "tools" / "mock_pacs_scp.py")],
    pathex=[str(ROOT / "src")],
    hiddenimports=hiddenimports,
    excludes=excludes,
)

app_exe = EXE(
    PYZ(app_a.pure),
    app_a.scripts,
    utf8,
    exclude_binaries=True,
    name="EndoscopeConsole",
    console=False,
    upx=False,
)
pacs_exe = EXE(
    PYZ(pacs_a.pure),
    pacs_a.scripts,
    utf8 + [("u", None, "OPTION")],  # 不缓冲输出，通信日志实时显示
    exclude_binaries=True,
    name="MockPACS",
    console=True,
    upx=False,
)

COLLECT(
    app_exe,
    app_a.binaries,
    app_a.datas,
    pacs_exe,
    pacs_a.binaries,
    pacs_a.datas,
    upx=False,
    name="EndoscopeConsole",
)
