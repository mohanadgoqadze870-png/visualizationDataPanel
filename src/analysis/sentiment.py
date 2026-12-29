import json
import logging
import os
import re
import threading
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import numpy as np

from src.config import ROOT
from src.storage.cache import Unavailable

LOG = logging.getLogger("vdp.sentiment")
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

MIN_MODEL_SIZES = {
    "config.json": 100,
    "tokenizer.json": 10_000,
    "model.onnx": 10_000_000,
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
_VALIDATED_CACHE: dict[Path, tuple[tuple, list[str]]] = {}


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


def _validate_model_file(
    file_path: Path, name: str, *, min_sizes: dict[str, int] | None = None
) -> str | None:
    """Return None if file is structurally valid, otherwise a concise reason string."""
    if not file_path.is_file():
        return "缺失"
    try:
        size = file_path.stat().st_size
    except OSError:
        return "不可读取"
    limits = MIN_MODEL_SIZES if min_sizes is None else min_sizes
    min_sz = limits.get(name, 1)
    if size < min_sz:
        return f"文件过小（{size} B < {min_sz} B）"
    if name.endswith(".json"):
        try:
            obj = json.loads(file_path.read_text(encoding="utf8"))
        except Exception:
            return "JSON 损坏"
        if not isinstance(obj, dict) or not obj:
            return "JSON 结构异常"
        if name == "tokenizer.json" and "model" not in obj and "version" not in obj:
            return "分词器结构异常"
        return None
    # ONNX binary sanity check: reject HTML/JSON/text error pages or all-zero files
    try:
        with file_path.open("rb") as fp:
            head = fp.read(64)
    except OSError:
        return "不可读取"
    if not head or all(b == 0 for b in head):
        return "文件内容全零或损坏"
    stripped = head.lstrip()
    if stripped.startswith((b"<", b"{", b"[", b"Not Found", b"Entry not found")):
        return "非有效 ONNX 二进制文件"
    return None


def _quarantine_file(file_path: Path) -> Path | None:
    if not file_path.is_file():
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    dest = file_path.with_name(f"{file_path.name}.corrupt.{stamp}")
    i = 1
    while dest.exists():
        i += 1
        dest = file_path.with_name(f"{file_path.name}.corrupt.{stamp}_{i}")
    try:
        file_path.replace(dest)
        LOG.warning("已隔离损坏模型文件 %s -> %s", file_path, dest)
        return dest
    except OSError:
        file_path.unlink(missing_ok=True)
        return None


def _invalid_files(
    folder: Path, *, min_sizes: dict[str, int] | None = None
) -> list[tuple[str, str]]:
    """Return list of (filename, reason) for missing or corrupt model files."""
    if min_sizes is None:
        fp = []
        for name in MODEL_FILES:
            p = folder / name
            if p.is_file():
                st = p.stat()
                fp.append((name, st.st_size, st.st_mtime_ns))
            else:
                fp.append((name, -1, -1))
        sig = tuple(fp)
        cached = _VALIDATED_CACHE.get(folder)
        if cached is not None and cached[0] == sig:
            return list(cached[1])
        bad = []
        for name in MODEL_FILES:
            reason = _validate_model_file(folder / name, name)
            if reason is not None:
                bad.append((name, reason))
        _VALIDATED_CACHE[folder] = (sig, bad)
        return list(bad)
    bad = []
    for name in MODEL_FILES:
        reason = _validate_model_file(folder / name, name, min_sizes=min_sizes)
        if reason is not None:
            bad.append((name, reason))
    return bad


def _missing_files(folder: Path) -> list[str]:
    return [name for name, _ in _invalid_files(folder)]


def model_status(path: Path | None = None) -> dict:
    folder = Path(path) if path is not None else ROOT / "models" / "finbert"
    bad = _invalid_files(folder)
    if not bad:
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
    corrupt = [(name, reason) for name, reason in bad if reason != "缺失"]
    with STATE_LOCK:
        cur = dict(_STATUS)
    if cur["state"] == "downloading":
        return cur
    if corrupt:
        detail = "；".join(f"{n}({r})" for n, r in corrupt)
        return {
            "state": "error",
            "file": corrupt[0][0],
            "host": cur.get("host", ""),
            "downloaded": 0,
            "total": 0,
            "percent": 0.0,
            "error": f"检测到本地 FinBERT 模型文件损坏：{detail}，点击重试将自动隔离并重新下载",
        }
    return cur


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


def ensure_model(
    path: Path | None = None,
    *,
    transport=None,
    min_sizes: dict[str, int] | None = None,
) -> Path:
    """Ensure FinBERT ONNX files exist and are structurally valid; quarantine corrupt files and re-download."""
    folder = Path(path) if path is not None else ROOT / "models" / "finbert"
    track_global = path is None
    with DOWNLOAD_LOCK:
        bad = _invalid_files(folder, min_sizes=min_sizes)
        if not bad:
            if track_global:
                _set_status(state="ready", file="", error="")
            return folder
        folder.mkdir(parents=True, exist_ok=True)
        # Quarantine any existing corrupt files before re-downloading
        missing = []
        for name, reason in bad:
            if reason != "缺失":
                _quarantine_file(folder / name)
            missing.append(name)
        _VALIDATED_CACHE.pop(folder, None)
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
                        if _validate_model_file(folder / name, name, min_sizes=min_sizes) is None:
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
                            if total > 0 and downloaded != total:
                                raise Unavailable(
                                    f"下载截断（{name} 仅收到 {downloaded}/{total} 字节）"
                                )
                            bad_reason = _validate_model_file(tmp, name, min_sizes=min_sizes)
                            if bad_reason is not None:
                                raise Unavailable(f"下载文件校验失败：{name} {bad_reason}")
                            tmp.replace(folder / name)
                        except Exception:
                            tmp.unlink(missing_ok=True)
                            raise
                _VALIDATED_CACHE.pop(folder, None)
                if track_global:
                    _set_status(state="ready", file="", error="")
                return folder
            except Exception as exc:
                last_err = str(exc) or type(exc).__name__
        err_msg = f"自动下载 FinBERT 模型失败（{last_err}），请检查网络或配置 HF_ENDPOINT 镜像后重试"
        if track_global:
            _set_status(state="error", error=err_msg)
        raise Unavailable(err_msg)


def start_background_download() -> bool:
    """Kick off a non-blocking background download if FinBERT files are missing or corrupt."""
    folder = ROOT / "models" / "finbert"
    if not _invalid_files(folder):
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


def _load_session(path: Path):
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
    tokenizer.enable_padding()
    tokenizer.enable_truncation(max_length=128)
    cfg = ort.SessionOptions()
    cfg.intra_op_num_threads = 3
    classifier = ort.InferenceSession(
        str(path / "model.onnx"), cfg, providers=["CPUExecutionProvider"]
    )
    return tokenizer, classifier


@lru_cache(maxsize=1)
def model():
    path = ensure_model()
    try:
        return _load_session(path)
    except Exception as first_exc:
        # Runtime load failure (e.g. corrupt ONNX payload): quarantine all 3 files and try one clean re-download
        LOG.warning("FinBERT 加载失败，正在隔离损坏文件并尝试重新下载：%s", first_exc)
        for name in MODEL_FILES:
            _quarantine_file(path / name)
        _VALIDATED_CACHE.pop(path, None)
        try:
            path = ensure_model()
            return _load_session(path)
        except Unavailable:
            raise
        except Exception as exc:
            _set_status(
                state="error",
                error=f"FinBERT 模型文件损坏且自愈重下后仍无法加载（{type(exc).__name__}）",
            )
            raise Unavailable(
                "本地 FinBERT 情绪模型文件损坏且自动修复失败，请检查网络后重试"
            ) from None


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
