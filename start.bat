@echo off
rem 内窥镜采集 Console 启动脚本（Windows）
rem 用法：双击本文件只启动程序；在命令行运行 start.bat --pacs 会同时在本机启动模拟 PACS
rem       （127.0.0.1:11112，Called AE = MOCK_PACS，在单独的窗口里运行，用完关掉那个窗口即可）
rem 第一次运行会自动创建 .venv 并安装依赖；requirements.txt 改过之后再运行会自动补装。
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "VENV=.venv"
set "PY=%VENV%\Scripts\python.exe"
set "STAMP=%VENV%\.requirements.installed"

if exist "%PY%" goto deps
echo 第一次运行：正在创建虚拟环境 .venv ……
where py >nul 2>nul
if %errorlevel%==0 (
    py -3.11 -m venv "%VENV%"
) else (
    python -m venv "%VENV%"
)
if not exist "%PY%" (
    echo 未找到 Python 3.11，请先从 https://www.python.org 安装 Python 3.11（安装时勾选 Add to PATH）。
    pause
    exit /b 1
)

:deps
fc /b requirements.txt "%STAMP%" >nul 2>nul
if %errorlevel%==0 goto pacs
echo 正在安装/更新依赖（只在第一次或 requirements.txt 变化时执行）……
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 (
    pause
    exit /b 1
)
copy /y requirements.txt "%STAMP%" >nul

:pacs
if /i not "%~1"=="--pacs" goto run
set "PYTHONPATH=src"
start "Mock PACS 127.0.0.1:11112" "%PY%" tools\mock_pacs_scp.py
set "PYTHONPATH="
echo 模拟 PACS 已在新窗口启动：127.0.0.1:11112，Called AE = MOCK_PACS

:run
echo 正在启动内窥镜采集 Console ……
"%PY%" run.py
if errorlevel 1 (
    echo 程序异常退出，请把上面的报错信息发给负责同学。
    pause
)
endlocal
