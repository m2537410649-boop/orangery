#!/bin/zsh
cd "$(dirname "$0")"
VENV_PY="$(cd .. && pwd)/.venv/bin/python"
echo "正在启动 CAD 数据集透明浏览器 (http://127.0.0.1:8766)..."
(sleep 1 && open "http://127.0.0.1:8766") &
exec "$VENV_PY" dataset_viewer.py --port 8766
