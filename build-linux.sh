#!/usr/bin/env bash
# 拾笺 Linux 构建脚本（在 Linux 上运行）
set -euo pipefail
cd "$(dirname "$0")"

PY=${PYTHON:-python3}
VENV=${VENV:-.venv-linux}

$PY -m venv "$VENV"
# shellcheck disable=SC1091
source "$VENV/bin/activate"

python -m pip install -U pip wheel
pip install -r requirements-linux.txt
pip install pyinstaller

python linux_main.py --self-test

pyinstaller --noconfirm --clean --distpath dist-linux --workpath build-linux \
    Shijian-Linux.spec

BIN=dist-linux/shijian-linux
chmod +x "$BIN"
"$BIN" --self-test
echo
echo "产物: $BIN"
echo "启动: $BIN --db ~/.config/QQ/nt_qq_xxx/nt_db/nt_msg.db --key '<密钥>' --api 8737"
