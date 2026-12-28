#!/bin/zsh
set -e
cd "${0:A:h}"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ ! -x .venv/bin/python ]]; then
  uv venv --python 3.11
fi
uv pip install --python .venv/bin/python -r requirements.txt
url=http://127.0.0.1:8766
page=/
if [[ "${1:-}" == "--analysis" ]]; then page=/analysis; fi
if curl -fsS --noproxy '*' "$url/status" 2>/dev/null | grep -q '"SEC_USER_AGENT"'; then
  open "$url$page"
  exit 0
fi
( for i in {1..60}; do
   if curl -fsS --noproxy '*' "$url/status" 2>/dev/null | grep -q '"SEC_USER_AGENT"'; then open "$url$page"; break; fi
   sleep 0.5
done ) &
exec .venv/bin/python p1.py
