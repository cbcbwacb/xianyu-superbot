#!/bin/bash
# launchd 前台常驻入口：不要用 start-local.sh（它检测到已运行会直接退出）
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x "./venv/bin/python" ]; then
  echo "venv 不存在: $(pwd)/venv/bin/python" >&2
  exit 1
fi

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

export PATH="$(pwd)/venv/bin:/Users/xjxx/.hermes/node/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
export TZ="${TZ:-Asia/Shanghai}"
export PYTHONUNBUFFERED=1
# 闲鱼是国内站点，运行期不要走 Clash
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy

mkdir -p data logs browser_data backups
# stderr 总量最多 500 MB（当前文件及历史文件），超限淘汰最旧内容。
exec ./venv/bin/python -u utils/daemon_runner.py logs/launchd.stderr.log ./venv/bin/python -u Start.py
