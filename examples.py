"""Generate live P2 examples without sending keys or using paid APIs."""
import json
import os
from src.analysis.service import analyze
from src.config import ROOT, load
from src.storage.cache import Cache

if __name__ == "__main__":
    os.environ.setdefault("MPLCONFIGDIR", str(ROOT / "data/mpl"))
    cfg = load()
    cache = Cache(ROOT / "data/cache.sqlite3")
    out = ROOT / "docs/examples"
    out.mkdir(parents=True, exist_ok=True)
    for module in ("backtest", "valuation", "portfolio", "sentiment", "peers", "macro"):
        result = analyze(cache, cfg, {"module": module, "symbol": "NVDA"})
        if module=="sentiment":
            result["data"].pop("rows")
        (out / f"{module}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
