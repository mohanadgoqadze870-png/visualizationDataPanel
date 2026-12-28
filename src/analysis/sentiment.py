import threading
from functools import lru_cache
from pathlib import Path

import httpx
import numpy as np

from src.config import ROOT
from src.storage.cache import Unavailable

LABELS = ["正面", "负面", "中性"]
LOCK = threading.Lock()
MODEL_URLS = {
    "config.json": "https://huggingface.co/Xenova/finbert/resolve/main/config.json",
    "tokenizer.json": "https://huggingface.co/Xenova/finbert/resolve/main/tokenizer.json",
    "model.onnx": "https://huggingface.co/Xenova/finbert/resolve/main/onnx/model_quantized.onnx",
}


def ensure_model(path: Path | None = None, *, transport=None) -> Path:
    """Ensure FinBERT ONNX files exist locally; auto-download on first run per plan §2."""
    folder = Path(path) if path is not None else ROOT / "models" / "finbert"
    missing = [name for name in MODEL_URLS if not (folder / name).is_file()]
    if not missing:
        return folder
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with httpx.Client(
            follow_redirects=True, timeout=120.0, transport=transport
        ) as client:
            for name in missing:
                url = MODEL_URLS[name]
                tmp = folder / f"{name}.tmp"
                with client.stream("GET", url) as resp:
                    if resp.status_code != 200:
                        raise Unavailable(f"首次下载 FinBERT 失败（HTTP {resp.status_code}）")
                    with tmp.open("wb") as fp:
                        for chunk in resp.iter_bytes():
                            fp.write(chunk)
                tmp.replace(folder / name)
    except Unavailable:
        raise
    except Exception as exc:
        raise Unavailable(f"首次自动下载 FinBERT 模型失败（{type(exc).__name__}），请检查网络后重试") from None
    return folder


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
