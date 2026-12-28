import json
import re
from datetime import UTC, datetime
from pathlib import Path

from src.config import ROOT

DEFAULT_WATCHLIST = ["NVDA", "AAPL", "MSFT"]
TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.-]{0,9}$")


def normalize_symbols(symbols):
    if not isinstance(symbols, (list, tuple)):
        raise ValueError("自选股列表格式不正确")
    cleaned = []
    seen = set()
    for raw in symbols:
        if not isinstance(raw, str):
            continue
        sym = raw.strip().upper()
        if not sym:
            continue
        if not TICKER_RE.fullmatch(sym):
            raise ValueError(f"股票代码格式不正确：{sym}")
        if sym not in seen:
            seen.add(sym)
            cleaned.append(sym)
    if not cleaned:
        raise ValueError("自选股列表至少保留 1 只股票")
    if len(cleaned) > 20:
        raise ValueError("自选股数量不能超过 20 只")
    return cleaned


def watchlist_path(root=None):
    return Path(ROOT if root is None else root) / "data" / "watchlist.json"


def load_watchlist(root=None):
    path = watchlist_path(root)
    if not path.is_file():
        return list(DEFAULT_WATCHLIST)
    try:
        payload = json.loads(path.read_text(encoding="utf8"))
        symbols = payload.get("symbols") if isinstance(payload, dict) else payload
        return normalize_symbols(symbols)
    except Exception:
        return list(DEFAULT_WATCHLIST)


def save_watchlist(symbols, root=None):
    cleaned = normalize_symbols(symbols)
    path = watchlist_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    payload = {
        "symbols": cleaned,
        "updated_at": datetime.now(UTC).isoformat(),
    }
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)
    return cleaned


def add_symbol(symbol, root=None):
    sym = str(symbol).strip().upper()
    if not TICKER_RE.fullmatch(sym):
        raise ValueError("股票代码格式不正确")
    current = load_watchlist(root)
    if sym not in current:
        current.append(sym)
    return save_watchlist(current, root)


def remove_symbol(symbol, root=None):
    sym = str(symbol).strip().upper()
    current = [s for s in load_watchlist(root) if s != sym]
    return save_watchlist(current, root)
