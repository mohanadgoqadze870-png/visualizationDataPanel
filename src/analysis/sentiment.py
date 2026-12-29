import os
import re
import threading
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import numpy as np

from src.config import ROOT
from src.storage.cache import Unavailable

LABELS = ["正面", "负面", "中性"]

_LEGAL_STOPWORDS = {
    "inc", "corp", "corporation", "ltd", "limited", "plc", "holdings", "holding",
    "group", "company", "co", "trust", "etf", "fund", "class", "shares", "series",
    "the", "and", "of", "for", "new", "global", "international", "technologies",
    "technology", "systems", "solutions", "partners", "capital", "financial",
    "bancorp", "bank", "energy", "motors", "pharmaceuticals", "biosciences",
    "incorporated", "american", "united", "states", "usa", "adr", "spdr",
    "ishares", "vanguard", "invesco", "vaneck", "select", "sector", "index",
}

_EXTRA_KEYWORDS = {
    "SPY": ["s&p 500", "s&p500", "sp500", "spdr"],
    "VOO": ["s&p 500", "s&p500", "vanguard"],
    "QQQ": ["nasdaq 100", "nasdaq-100", "invesco qqq"],
    "GLD": ["gold", "bullion"],
    "TLT": ["treasury", "treasuries", "bond"],
    "SOXX": ["semiconductor", "chip"],
    "GOOGL": ["google", "alphabet"],
    "GOOG": ["google", "alphabet"],
    "META": ["meta", "facebook", "instagram", "whatsapp"],
    "AMZN": ["amazon", "aws"],
    "SPCX": ["spacex", "starlink", "space exploration"],
    "BRK.B": ["berkshire", "buffett"],
    "BRK.A": ["berkshire", "buffett"],
    "MSTR": ["microstrategy", "strategy"],
    "TSM": ["tsmc", "taiwan semiconductor"],
}


def symbol_keywords(symbol: str) -> list[str]:
    from src.providers.symbols import _KNOWN_MAP

    kws = [symbol.lower()]
    if "." in symbol:
        kws.append(symbol.replace(".", "-").lower())
    if symbol in _EXTRA_KEYWORDS:
        kws.extend(_EXTRA_KEYWORDS[symbol])
    info = _KNOWN_MAP.get(symbol)
    if info:
        _, en, aliases = info
        for alias in aliases:
            if alias.isascii() and len(alias) >= 3:
                kws.append(alias.lower())
        for tok in re.findall(r"[A-Za-z0-9&'-]+", en or ""):
            tl = tok.lower().strip("'-")
            if len(tl) >= 3 and tl not in _LEGAL_STOPWORDS:
                kws.append(tl)
    return list(dict.fromkeys(kws))


def headline_is_direct(title: str, keywords: list[str]) -> bool:
    tl = (title or "").lower()
    for kw in keywords:
        if len(kw) <= 3:
            if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", tl):
                return True
        elif kw in tl:
            return True
    return False
LOCK = threading.Lock()
DOWNLOAD_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()

MODEL_FILES = {
    "config.json": "config.json",
    "tokenizer.json": "tokenizer.json",
    "model.onnx": "onnx/model_quantized.onnx",
}

_STATUS = {
    "state": "pending",  # "ready" | "downloading" | "pending" | "error"
    "file": "",
    "host": "",
    "downloaded": 0,
    "total": 0,
    "percent": 0.0,
    "error": "",
}


def _set_status(**updates):
    with STATE_LOCK:
        _STATUS.update(updates)
        dl = _STATUS["downloaded"]
        tot = _STATUS["total"]
        if _STATUS["state"] == "ready":
            _STATUS["percent"] = 100.0
        elif tot > 0:
            _STATUS["percent"] = round(min(99.9, dl / tot * 100.0), 1)
        else:
            _STATUS["percent"] = 0.0


def _missing_files(folder: Path) -> list[str]:
    return [name for name in MODEL_FILES if not (folder / name).is_file()]


def model_status(path: Path | None = None) -> dict:
    folder = Path(path) if path is not None else ROOT / "models" / "finbert"
    if not _missing_files(folder):
        disk_bytes = sum((folder / name).stat().st_size for name in MODEL_FILES)
        with STATE_LOCK:
            return {
                "state": "ready",
                "file": "",
                "host": _STATUS["host"] or "local",
                "downloaded": _STATUS["downloaded"] or disk_bytes,
                "total": _STATUS["total"] or disk_bytes,
                "percent": 100.0,
                "error": "",
            }
    with STATE_LOCK:
        return dict(_STATUS)


def _candidate_sources() -> list[tuple[str, str, bool]]:
    """Return list of (label, base_url, trust_env) in priority order."""
    custom = (os.environ.get("HF_ENDPOINT") or "").strip().rstrip("/")
    out = []
    if custom:
        out.append(
            (urlsplit(custom).netloc or custom, f"{custom}/Xenova/finbert/resolve/main", True)
        )
    out.extend(
        [
            ("modelscope.cn", "https://modelscope.cn/models/Xenova/finbert/resolve/master", False),
            ("modelscope.cn (proxy)", "https://modelscope.cn/models/Xenova/finbert/resolve/master", True),
            ("hf-mirror.com", "https://hf-mirror.com/Xenova/finbert/resolve/main", True),
            ("huggingface.co", "https://huggingface.co/Xenova/finbert/resolve/main", True),
        ]
    )
    return out


def ensure_model(path: Path | None = None, *, transport=None) -> Path:
    """Ensure FinBERT ONNX files exist locally; auto-download with ModelScope/HF fallback and live progress."""
    folder = Path(path) if path is not None else ROOT / "models" / "finbert"
    track_global = path is None
    with DOWNLOAD_LOCK:
        missing = _missing_files(folder)
        if not missing:
            if track_global:
                _set_status(state="ready", file="", error="")
            return folder
        folder.mkdir(parents=True, exist_ok=True)
        sources = (
            [("huggingface.co", "https://huggingface.co/Xenova/finbert/resolve/main", True)]
            if transport is not None
            else _candidate_sources()
        )
        timeout = httpx.Timeout(connect=6.0, read=30.0, write=10.0, pool=10.0)
        last_err = "网络连接超时"
        for label, base_url, trust_env in sources:
            try:
                client_kwargs = dict(
                    follow_redirects=True,
                    timeout=timeout,
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                if transport is not None:
                    client_kwargs["transport"] = transport
                else:
                    client_kwargs["trust_env"] = trust_env
                with httpx.Client(**client_kwargs) as client:
                    for name in list(missing):
                        if (folder / name).is_file():
                            continue
                        url = f"{base_url}/{MODEL_FILES[name]}"
                        tmp = folder / f"{name}.tmp"
                        if track_global:
                            _set_status(
                                state="downloading",
                                file=name,
                                host=label,
                                downloaded=0,
                                total=0,
                                error="",
                            )
                        try:
                            with client.stream("GET", url) as resp:
                                if resp.status_code != 200:
                                    raise Unavailable(f"HTTP {resp.status_code}")
                                total = int(resp.headers.get("Content-Length") or 0)
                                downloaded = 0
                                if track_global:
                                    _set_status(total=total, downloaded=0)
                                with tmp.open("wb") as fp:
                                    for chunk in resp.iter_bytes(chunk_size=131072):
                                        if not chunk:
                                            continue
                                        fp.write(chunk)
                                        downloaded += len(chunk)
                                        if track_global:
                                            _set_status(downloaded=downloaded)
                            tmp.replace(folder / name)
                        except Exception:
                            tmp.unlink(missing_ok=True)
                            raise
                if track_global:
                    _set_status(state="ready", file="", error="")
                return folder
            except Exception as exc:
                last_err = str(exc) or type(exc).__name__
        err_msg = f"首次自动下载 FinBERT 模型失败（{last_err}），请检查网络或配置 HF_ENDPOINT 镜像后重试"
        if track_global:
            _set_status(state="error", error=err_msg)
        raise Unavailable(err_msg)


def start_background_download() -> bool:
    """Kick off a non-blocking background download if FinBERT files are missing."""
    folder = ROOT / "models" / "finbert"
    if not _missing_files(folder):
        _set_status(state="ready", file="", error="")
        return False
    with STATE_LOCK:
        if _STATUS["state"] == "downloading":
            return True
        _STATUS.update(
            state="downloading",
            file="model.onnx",
            host="",
            downloaded=0,
            total=0,
            percent=0.0,
            error="",
        )

    def _worker():
        try:
            ensure_model()
        except Exception:
            pass

    threading.Thread(target=_worker, name="finbert-download", daemon=True).start()
    return True


@lru_cache(maxsize=1)
def model():
    import onnxruntime as ort
    from tokenizers import Tokenizer

    path = ensure_model()
    tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
    tokenizer.enable_padding()
    tokenizer.enable_truncation(max_length=128)
    cfg = ort.SessionOptions()
    cfg.intra_op_num_threads = 3
    classifier = ort.InferenceSession(
        str(path / "model.onnx"), cfg, providers=["CPUExecutionProvider"]
    )
    return tokenizer, classifier


def classify(titles):
    with LOCK:
        tokenizer, session = model()
        output = []
        for i in range(0, len(titles), 8):
            encoded = tokenizer.encode_batch(titles[i : i + 8])
            tensors = {
                "input_ids": np.array([t.ids for t in encoded], dtype=np.int64),
                "attention_mask": np.array(
                    [t.attention_mask for t in encoded], dtype=np.int64
                ),
                "token_type_ids": np.array(
                    [t.type_ids for t in encoded], dtype=np.int64
                ),
            }
            logits = session.run(
                None, {k.name: tensors[k.name] for k in session.get_inputs()}
            )[0]
            probs = np.exp(logits - logits.max(axis=1, keepdims=True))
            probs /= probs.sum(axis=1, keepdims=True)
            output.extend((LABELS[p.argmax()], float(p.max())) for p in probs)
        return output
