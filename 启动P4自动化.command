#!/bin/zsh
set -e
cd "${0:A:h}"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ ! -x .venv/bin/python ]]; then
  uv venv --python 3.11
fi
uv pip install --python .venv/bin/python -r requirements.txt
if [[ "${1:-}" == "--daemon" ]]; then
  exec .venv/bin/python -m src.scheduler
fi
echo "▶ 立即执行一次盘后更新并生成今日研究报告..."
.venv/bin/python -m src.scheduler --run-now
echo ""
echo "▶ 启动常驻定时调度器（美东交易日盘后自动更新与出报，按 Ctrl+C 停止）..."
exec .venv/bin/python -m src.scheduler
