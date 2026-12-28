#!/bin/zsh
set -e
cd "${0:A:h}"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ ! -x .venv/bin/python ]]; then
  uv venv --python 3.11
  uv pip sync requirements.txt
fi
.venv/bin/python demo.py
if [[ "${1:-}" != "--check" ]]; then
  open P0.html
fi
