import json
import subprocess
import threading
import time
from src.config import ROOT

DIRECTORY = ROOT.parents[1] / "Horizon"
SNAPSHOT = DIRECTORY / "data/stream.json"
LOCK = threading.Lock()
last_attempt = 0
warning = ""


def snapshot():
    try:
        data = json.loads(SNAPSHOT.read_text())
    except (ValueError, OSError):
        return {"error": warning or "暂时没有可用快照"}
    return {**data, "warning": warning}


def refresh(force=False):
    global last_attempt, warning
    with LOCK:
        now = time.time()
        age = now - SNAPSHOT.stat().st_mtime if SNAPSHOT.exists() else float("inf")
        if now - last_attempt < 60 or (not force and age < 1800):
            return snapshot()
        last_attempt = now
        try:
            subprocess.run(
                [DIRECTORY / ".venv/bin/python", "stream.py"],
                cwd=DIRECTORY,
                check=True,
                capture_output=True,
                timeout=240,
            )
            warning = ""
        except (OSError, subprocess.SubprocessError):
            warning = "更新失败，暂用最近的本地快照。"
        return snapshot()
