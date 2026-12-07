#!/bin/bash
# 本机启动：venv + Node + .env
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x "./venv/bin/python" ]; then
  echo "venv 不存在，请先用 pyenv 3.11.9 创建: /Users/xjxx/.pyenv/versions/3.11.9/bin/python -m venv venv"
  exit 1
fi

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

export PATH="$(pwd)/venv/bin:/Users/xjxx/.hermes/node/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export TZ="${TZ:-Asia/Shanghai}"

if pgrep -f "[S]tart.py" >/dev/null 2>&1; then
  echo "Start.py 已在运行。Web: http://127.0.0.1:${API_PORT:-8090}"
  exit 0
fi

mkdir -p data logs browser_data backups
echo "启动闲鱼管理系统 -> http://127.0.0.1:${API_PORT:-8090}"
exec ./venv/bin/python -u Start.py
