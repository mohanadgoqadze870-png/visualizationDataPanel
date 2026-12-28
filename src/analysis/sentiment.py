import os
import threading
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import numpy as np

from src.config import ROOT
from src.storage.cache import Unavailable

LABELS = ["正面", "负面", "中性"]
LOCK = threading.Lock()
DOWNLOAD_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()

MODEL_FILES = {
    "config.json": "Xenova/finbert/resolve/main/config.json",
    "tokenizer.json": "Xenova/finbert/resolve/main/tokenizer.json",
    "model.onnx": "Xenova/finbert/resolve/main/onnx/model_quantized.onnx",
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
        with STATE_LOCK:
            return {
                "state": "ready",
                "file": "",
                "host": _STATUS["host"],
                "downloaded": _STATUS["downloaded"],
                "total": _STATUS["total"],
                "percent": 100.0,
                "error": "",
            }
    with STATE_LOCK:
        return dict(_STATUS)


def _candidate_hosts() -> list[str]:
    custom = (os.environ.get("HF_ENDPOINT") or "").strip().rstrip("/")
    hosts = [custom] if custom else []
    for h in ("https://hf-mirror.com", "https://huggingface.co"):
        if h not in hosts:
            hosts.append(h)
    return hosts


def ensure_model(path: Path | None = None, *, transport=None) -> Path:
    """Ensure FinBERT ONNX files exist locally; auto-download with mirror fallback and live progress."""
    folder = Path(path) if path is not None else ROOT / "models" / "finbert"
    track_global = path is None
    with DOWNLOAD_LOCK:
        missing = _missing_files(folder)
        if not missing:
            if track_global:
                _set_status(state="ready", file="", error="")
            return folder
        folder.mkdir(parents=True, exist_ok=True)
        hosts = ["https://huggingface.co"] if transport is not None else _candidate_hosts()
        timeout = httpx.Timeout(connect=6.0, read=30.0, write=10.0, pool=10.0)
        last_err = "网络连接超时"
        for host in hosts:
            host_name = urlsplit(host).netloc or host
            try:
                with httpx.Client(
                    follow_redirects=True, timeout=timeout, transport=transport
                ) as client:
                    for name in list(missing):
                        if (folder / name).is_file():
                            continue
                        url = f"{host}/{MODEL_FILES[name]}"
                        tmp = folder / f"{name}.tmp"
                        if track_global:
                            _set_status(
                                state="downloading",
                                file=name,
                                host=host_name,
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
