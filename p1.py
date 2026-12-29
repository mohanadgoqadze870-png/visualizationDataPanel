import json
import os
import re
import secrets
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from src.config import ROOT, load, save_credentials
from src.providers.edgar import Edgar
from src.providers import horizon
from src.storage.cache import Cache, Unavailable
from src.storage.db import atomic_write_text, database
from src.storage.watchlist import load_watchlist_with_status, save_watchlist

os.environ.setdefault("MPLCONFIGDIR", str(ROOT / "data/mpl"))
ANALYSIS_LOCK = threading.Lock()
HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT", "8766"))
ORIGIN = f"http://{HOST}:{PORT}"
TOKEN = secrets.token_hex(24)
LOCK = threading.Lock()
TRANSLATE_LOCK = threading.Lock()
FIELDS = {
    "prices",
    "financials",
    "forecasts",
    "holders",
    "insiders",
    "news",
    "peers",
    "filings",
    "form4",
    "berkshire",
    "berkshire_diff",
    "fmp",
}
SERIES = {"GDP", "UNRATE", "CPIAUCSL", "FEDFUNDS"}


def translate(df):
    path = ROOT.parents[1] / "Horizon"
    with TRANSLATE_LOCK:
        file = ROOT / "data/news_zh.json"
        known = json.loads(file.read_text(encoding="utf8")) if file.exists() else {}
        new = [s for s in df["新闻标题"] if s not in known]
        if new:
            r = subprocess.run(
                [path / ".translate/bin/python", "translate.py"],
                cwd=path,
                input=json.dumps(new),
                text=True,
                capture_output=True,
                check=True,
                timeout=60,
            )
            known.update(zip(new, json.loads(r.stdout), strict=True))
            atomic_write_text(file, json.dumps(known, ensure_ascii=False))
        df.insert(0, "中文机译", [known.get(s) for s in df["新闻标题"]])


def query(cache, cfg, symbol, field):
    if isinstance(symbol, str) and (symbol.startswith("^") or "=" in symbol):
        raise Unavailable(
            "暂不支持指数或期货代码（如 ^GSPC、GC=F）；请改用对应美股 ETF（如 SPY、QQQ、GLD）"
        )
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", symbol):
        raise Unavailable("股票代码格式不正确")
    if not isinstance(field, str):
        raise Unavailable("未知的数据类型")
    provider = Edgar(cfg, cache, symbol)
    if field in SERIES:
        df, m = provider.fred(field)
    elif field in FIELDS:
        df, m = getattr(provider, field)()
    else:
        raise Unavailable("未知的数据类型")
    if field == "news":
        try:
            translate(df)
        except Exception:
            df.attrs["warning"] = " · ".join(
                filter(None, [df.attrs.get("warning"), "本地翻译暂不可用，保留英文"])
            )
    return dict(
        rows=json.loads(df.to_json(orient="records", force_ascii=False)),
        source=m.source,
        at=m.fetched_at.isoformat(),
        endpoint=m.endpoint,
        license=m.license_note,
        stale=m.stale,
        **df.attrs,
    )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200, mime="application/json"):
        body = (
            data
            if isinstance(data, bytes)
            else json.dumps(data, ensure_ascii=False).encode()
        )
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != ORIGIN[7:]:
            return self.reply({}, 403)
        assets = {
            "/": ("index.html", "text/html"),
            "/analysis": ("analysis.html", "text/html"),
            "/analysis.css": ("analysis.css", "text/css"),
            "/analysis.js": ("analysis.js", "text/javascript"),
            "/charts.js": ("vendor/echarts.min.js", "text/javascript"),
            "/app.js": ("app.js", "text/javascript"),
            "/style.css": ("style.css", "text/css"),
        }
        if self.path.startswith("/analysis?") or self.path.startswith("/?"):
            self.path = self.path.partition("?")[0]
        if self.path in assets:
            file, mime = assets[self.path]
            return self.reply((ROOT / "src/app" / file).read_bytes(), mime=mime)
        if self.path == "/stream":
            snap = horizon.snapshot()
            return self.reply(snap, 503 if "error" in snap else 200)
        if self.path == "/watchlist":
            syms, warn = load_watchlist_with_status()
            payload = {"symbols": syms}
            if warn:
                payload["warning"] = warn
            return self.reply(payload)
        if self.path.startswith("/search"):
            from src.providers.symbols import search_symbols

            qs = parse_qs(urlsplit(self.path).query)
            q = (qs.get("q") or [""])[0]
            return self.reply({"items": search_symbols(q, limit=8)})
        if self.path == "/automation":
            from src.scheduler import automation_snapshot

            return self.reply(
                automation_snapshot(scheduler=getattr(self.server, "scheduler", None))
            )
        if self.path == "/model-status":
            from src.analysis.sentiment import model_status

            return self.reply(model_status())
        if self.path.startswith("/report?"):
            from src.analysis.report import read_report

            qs = parse_qs(urlsplit(self.path).query)
            name = (qs.get("name") or [""])[0]
            try:
                return self.reply({"name": name, "markdown": read_report(name)})
            except (ValueError, FileNotFoundError) as e:
                return self.reply({"error": str(e)}, 404)
        if self.path == "/status":
            # Guard against cross-site browser probes; note this app is strictly bound to 127.0.0.1
            fetch_site = (self.headers.get("Sec-Fetch-Site") or "").lower()
            if fetch_site and fetch_site not in ("same-origin", "same-site", "none"):
                return self.reply({"error": "禁止跨站访问"}, 403)
            cfg = load()
            return self.reply(
                {
                    "token": TOKEN,
                    "enabled": {k: bool(v) for k, v in cfg.credentials.items()},
                    "ai": {"base_url": cfg.base_url, "model": cfg.model},
                    **({"warnings": list(cfg.warnings)} if cfg.warnings else {}),
                }
            )
        self.reply({}, 404)

    def do_POST(self):
        if (
            self.headers.get("Host") != ORIGIN[7:]
            or self.headers.get("Origin") != ORIGIN
            or self.headers.get("X-Panel") != TOKEN
            or self.headers.get_content_type() != "application/json"
        ):
            return self.reply({"error": "请刷新本地页面后再操作"}, 403)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n <= 0 or n > 8192:
                raise ValueError
            data = json.loads(self.rfile.read(n))
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self.reply({"error": "请求格式有误"}, 400)
        try:
            if self.path == "/analysis":
                from src.analysis.service import analyze

                with self.server.cache.force_refresh(data.get("force") is True):
                    result = analyze(self.server.cache, load(), data)
                json.dumps(result, allow_nan=False)
                return self.reply(result)
            if self.path == "/analysis/ai":
                from src.analysis import llm_summary

                context = str(data.get("context") or "").strip()
                if not context or len(context) > 16000:
                    return self.reply({"error": "缺少可供解读的结构化数据"}, 400)
                res = llm_summary.summarize(context, load())
                return self.reply(
                    {
                        "status": res.status,
                        "model": res.model,
                        "text": res.text,
                        "reason": res.reason,
                        "usage": res.usage,
                    }
                )
            if self.path == "/stream":
                snap = horizon.refresh(data.get("force") is True)
                return self.reply(snap, 503 if "error" in snap else 200)
            if self.path == "/settings":
                with LOCK:
                    try:
                        save_credentials(data.get("set", {}), data.get("clear", []))
                    except ValueError as e:
                        return self.reply({"error": str(e)}, 400)
                    with (
                        self.server.cache.locks["financialmodelingprep.com"],
                        self.server.cache.locks["api.stlouisfed.org"],
                        self.server.cache.locks["sec"],
                    ):
                        self.server.cache.errors.clear()
                return self.reply({"ok": True})
            if self.path == "/watchlist":
                try:
                    saved = save_watchlist(data.get("symbols"))
                except ValueError as e:
                    return self.reply({"error": str(e)}, 400)
                return self.reply({"symbols": saved})
            if self.path == "/model-download":
                from src.analysis.sentiment import model_status, start_background_download

                start_background_download()
                return self.reply(model_status())
            if self.path == "/report/delete":
                from src.analysis.report import delete_report
                from src.scheduler import automation_snapshot

                try:
                    deleted = delete_report(data.get("name"))
                except ValueError as e:
                    return self.reply({"error": str(e)}, 400)
                except FileNotFoundError as e:
                    return self.reply({"error": str(e)}, 404)
                return self.reply(
                    {
                        "deleted": deleted,
                        "snapshot": automation_snapshot(
                            scheduler=getattr(self.server, "scheduler", None)
                        ),
                    }
                )
            if self.path == "/automation/run":
                from src.scheduler import JOB_FUNCS, automation_snapshot, job_run_all

                job_id = data.get("job")
                allowed_jobs = {**JOB_FUNCS, "run_all": job_run_all}
                if not isinstance(job_id, str) or job_id not in allowed_jobs:
                    return self.reply({"error": "未知自动化任务"}, 400)
                with ANALYSIS_LOCK:
                    cfg = load()
                    fn = allowed_jobs[job_id]
                    kwargs = {"cfg": cfg, "cache": self.server.cache}
                    if job_id in ("daily_report", "run_all"):
                        kwargs["include_ai"] = bool(data.get("include_ai", True))
                    entry = fn(**kwargs)
                return self.reply(
                    {
                        "entry": entry,
                        "snapshot": automation_snapshot(
                            scheduler=getattr(self.server, "scheduler", None)
                        ),
                    }
                )
            if self.path == "/data":
                with self.server.cache.force_refresh(data.get("force") is True):
                    output = query(
                        self.server.cache, load(), data.get("symbol"), data.get("field")
                    )
                return self.reply(output)
            self.reply({}, 404)
        except Unavailable as e:
            msg = str(e)
            if "请先填写" in msg:
                self.reply({"error": msg, "code": "missing_key"}, 400)
            elif "密钥无效" in msg or "无效或格式错误" in msg:
                self.reply({"error": msg, "code": "invalid_key"}, 400)
            elif "暂不支持指数或期货" in msg:
                self.reply({"error": msg, "code": "unsupported_instrument"}, 400)
            elif "ETF 基金" in msg or "为优先股" in msg:
                self.reply({"error": msg, "code": "not_applicable"}, 400)
            elif "HTTP 402" in msg or "免费套餐" in msg:
                self.reply({"error": msg, "code": "plan_restricted"}, 402)
            elif "HTTP 404" in msg or "未找到该股票代码" in msg:
                self.reply({"error": msg, "code": "not_found"}, 404)
            elif any(
                k in msg
                for k in ("格式不正确", "请输入", "请选择", "未知", "必须", "须高于")
            ):
                self.reply({"error": msg, "code": "invalid_request"}, 400)
            else:
                self.reply({"error": msg, "code": "unavailable"}, 503)
        except Exception:
            self.reply(
                {"error": "数据格式变化或本地处理失败，未填入估算值。", "code": "internal_error"},
                500,
            )


if __name__ == "__main__":
    os.umask(0o077)
    with database(load().db):
        pass
    try:
        from src.analysis.sentiment import start_background_download

        if start_background_download():
            print("▶ 首次运行：正在后台自动下载 FinBERT 情绪模型（网页可立即打开使用）", flush=True)
    except Exception:
        pass
    bg_scheduler = None
    if os.environ.get("P4_DISABLE_SCHEDULER") != "1":
        try:
            from src.scheduler import build_scheduler

            bg_scheduler = build_scheduler(None, background=True)
            bg_scheduler.start()
        except Exception:
            bg_scheduler = None
    with ThreadingHTTPServer((HOST, PORT), Handler) as server:
        server.cache = Cache(ROOT / "data/cache.sqlite3")
        server.scheduler = bg_scheduler
        if (
            bg_scheduler is not None
            and os.environ.get("P4_DISABLE_CATCHUP") != "1"
        ):
            def _startup_catchup():
                try:
                    from src.scheduler import catch_up_missed_jobs

                    ran = catch_up_missed_jobs(cache=server.cache)
                    if ran:
                        print("▶ 已自动补跑昨夜美股盘后任务：", ", ".join(ran), flush=True)
                except Exception:
                    pass

            threading.Thread(target=_startup_catchup, daemon=True).start()
        print(
            "美股投研终端",
            ORIGIN,
            "(已启用 P4 后台定时任务)" if bg_scheduler else "",
            "按 Ctrl+C 停止",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if bg_scheduler is not None:
                bg_scheduler.shutdown(wait=False)
