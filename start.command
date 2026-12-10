#!/bin/bash
# 内窥镜采集 Console 启动脚本（macOS / Linux）
#
# 用法：
#   双击本文件，或在终端运行 ./start.command      只启动程序
#   ./start.command --pacs                          同时在本机启动模拟 PACS（127.0.0.1:11112，Called AE = MOCK_PACS）
#
# 第一次运行会自动创建 .venv 并安装依赖；requirements.txt 改过之后再运行会自动补装。

cd "$(dirname "$0")" || exit 1

VENV=".venv"
PY="$VENV/bin/python"
STAMP="$VENV/.requirements.installed"

pause_and_exit() {
    echo
    read -r -p "按回车键关闭窗口……" _
    exit "${1:-1}"
}

# 1. 虚拟环境
if [ ! -x "$PY" ]; then
    BASE_PY="$(command -v python3.11 || true)"
    if [ -z "$BASE_PY" ]; then
        echo "未找到 Python 3.11。macOS 可先运行：brew install python@3.11"
        pause_and_exit 1
    fi
    echo "第一次运行：正在创建虚拟环境 .venv ……"
    "$BASE_PY" -m venv "$VENV" || pause_and_exit 1
fi

# 2. 依赖（requirements.txt 没变就跳过）
if ! cmp -s requirements.txt "$STAMP"; then
    echo "正在安装/更新依赖（只在第一次或 requirements.txt 变化时执行）……"
    "$PY" -m pip install -r requirements.txt || pause_and_exit 1
    cp requirements.txt "$STAMP"
fi

# 3. 可选：本机模拟 PACS，程序退出时一起关掉
if [ "$1" = "--pacs" ]; then
    mkdir -p data
    PYTHONPATH=src "$PY" tools/mock_pacs_scp.py > data/mock_pacs.log 2>&1 &
    PACS_PID=$!
    trap 'kill "$PACS_PID" 2>/dev/null' EXIT
    sleep 1
    if kill -0 "$PACS_PID" 2>/dev/null; then
        echo "模拟 PACS 已启动：127.0.0.1:11112，Called AE = MOCK_PACS（日志：data/mock_pacs.log）"
    else
        echo "模拟 PACS 启动失败（端口 11112 可能已被占用），详见 data/mock_pacs.log；程序照常启动。"
    fi
fi

# 4. 启动程序
echo "正在启动内窥镜采集 Console ……"
"$PY" run.py
STATUS=$?
if [ "$STATUS" -ne 0 ]; then
    echo "程序异常退出（退出码 $STATUS），请把上面的报错信息发给负责同学。"
    pause_and_exit "$STATUS"
fi
