#!/bin/bash
# 野猫修字台（NekoType）macOS 一键启动脚本 — 咲良田的野猫汉化组制作
set -e
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  PY=""
  for cand in /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3 /usr/local/bin/python3 python3; do
    if command -v "$cand" >/dev/null 2>&1; then
      PY="$cand"
      break
    fi
  done
  if [ -z "$PY" ]; then
    echo "未找到 Python 3（建议 3.11~3.13）。请先安装 Python 或直接从 GitHub Releases 下载免装版。"
    read -n 1 -s -r -p "按任意键退出..."
    exit 1
  fi
  echo "[NekoType] 首次运行：正在创建虚拟环境并安装 4 个核心依赖..."
  "$PY" -m venv .venv
  .venv/bin/python -m pip install --upgrade pip --quiet
  .venv/bin/python -m pip install -r requirements.txt
fi

exec .venv/bin/python -m nekotype "$@"
