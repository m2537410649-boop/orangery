#!/bin/bash
# 双击打开「工程量计算 · 水管」网页（本机运行，关掉这个终端窗口就停止）
cd "$(dirname "$0")"
"$(cd .. && pwd)/.venv/bin/python" app/server.py --open
