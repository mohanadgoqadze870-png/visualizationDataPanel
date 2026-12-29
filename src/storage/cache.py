import json
import sqlite3
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import UTC, datetime
from urllib.parse import urlencode, urljoin, urlsplit

import httpx

from src.providers.base import SourceMeta


class _CachedResponse:
    """Minimal httpx.Response-like wrapper for validating cached bytes."""

    def __init__(self, content: bytes):
        self.content = content

    @property
    def text(self) -> str:
        return self.content.decode("utf8", "replace")

    def json(self):
        return json.loads(self.content)


class Unavailable(Exception):
    pass


class Cache:
    def __init__(self, path, transport=None):
        self.path = path
        self.client = httpx.Client(
            transport=transport,
            timeout=15,
            follow_redirects=False,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
            },
        )
        self.locks = defaultdict(threading.Lock)
        self.url_locks = defaultdict(threading.Lock)
        self.pace_lock = threading.Lock()
        self.next = defaultdict(float)
        self.errors = {}
        self._tls = threading.local()
        with sqlite3.connect(path) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS responses(url TEXT PRIMARY KEY, at REAL NOT NULL, body BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS usage(day TEXT PRIMARY KEY, n INTEGER NOT NULL);
            """)

    def evict(self, url: str) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("DELETE FROM responses WHERE url=?", (url,))
        self.errors.pop(url, None)

    @contextmanager
    def force_refresh(self, enabled=True):
        prev = getattr(self._tls, "force", False)
        self._tls.force = bool(enabled)
        try:
            yield
        finally:
            self._tls.force = prev

    def get(
        self,
        cfg,
        name,
        url,
        ttl,
        *,
        params=None,
        key=None,
        note="仅供个人研究",
        valid=None,
        force=False,
        timeout=None,
    ):
        bypass = bool(force or getattr(self._tls, "force", False))
        host = urlsplit(url).hostname
        sec = host in ("www.sec.gov", "data.sec.gov")
        group = "sec" if sec else host
        params = dict(params or {})
        public = url + ("?" + urlencode(params) if params else "")
        headers = {}
        if host == "fred.stlouisfed.org":
            headers["User-Agent"] = "MarketPanel/2.0 (personal research)"
        if sec:
            if not cfg.credentials["SEC_USER_AGENT"]:
                raise Unavailable("请先填写 SEC 英文名称和邮箱")
            headers["User-Agent"] = cfg.credentials["SEC_USER_AGENT"]
        if key:
            expected = {
                "FMP_API_KEY": "financialmodelingprep.com",
                "FRED_API_KEY": "api.stlouisfed.org",
            }[key]
            if host != expected or not url.startswith("https://"):
                raise Unavailable("接口地址错误")
            if not cfg.credentials[key]:
                raise Unavailable("请先填写 " + key)
            params["apikey" if key == "FMP_API_KEY" else "api_key"] = cfg.credentials[
                key
            ]
        with self.url_locks[public]:
            with sqlite3.connect(self.path) as db:
                old = db.execute(
                    "SELECT at, body FROM responses WHERE url=?", (public,)
                ).fetchone()

            def pack(at, body, state, error="", final_url=None):
                meta = SourceMeta(
                    name,
                    datetime.fromtimestamp(at, UTC),
                    final_url or public,
                    note,
                    bool(error),
                )
                return body, meta, state, error

            if old and not bypass and time.time() - old[0] < ttl:
                cache_ok = bool(old[1])
                if cache_ok and valid is not None:
                    try:
                        cache_ok = bool(valid(_CachedResponse(old[1])))
                    except Exception:
                        cache_ok = False
                if cache_ok:
                    return pack(*old, "缓存")
                # Self-heal corrupted cache entry: evict and re-fetch fresh
                with sqlite3.connect(self.path) as db:
                    db.execute("DELETE FROM responses WHERE url=?", (public,))
                old = None
            try:
                if bypass:
                    self.errors.pop(public, None)
                else:
                    until, reason = self.errors.get(public, (0, ""))
                    if time.monotonic() < until:
                        raise Unavailable(reason)
                host_until, host_reason = self.errors.get("host:" + host, (0, ""))
                if time.monotonic() < host_until:
                    raise Unavailable(host_reason)
                final_public = public
                for attempt in range(2):
                    # Reserve polite per-host pacing slot without holding lock during network I/O
                    interval = 1 / cfg.sec_rps if sec else 1.1
                    with self.pace_lock:
                        now_m = time.monotonic()
                        slot = max(now_m, self.next[group])
                        self.next[group] = slot + interval
                    wait_s = slot - now_m
                    if wait_s > 0:
                        time.sleep(wait_s)
                    if key == "FMP_API_KEY":
                        day = datetime.now(UTC).date().isoformat()
                        with sqlite3.connect(self.path) as db:
                            db.execute("BEGIN IMMEDIATE")
                            db.execute(
                                "INSERT OR IGNORE INTO usage VALUES (?,0)", (day,)
                            )
                            if not db.execute(
                                "UPDATE usage SET n=n+1 WHERE day=? AND n<?",
                                (day, cfg.fmp_daily_limit),
                            ).rowcount:
                                raise Unavailable("已达本地 FMP 每日请求上限")
                    try:
                        req_kwargs = {"params": params, "headers": headers}
                        if timeout is not None:
                            req_kwargs["timeout"] = timeout
                        r = self.client.get(url, **req_kwargs)
                        # Follow up to 2 safe same-host HTTPS redirects (e.g. /stocks/gld -> /etf/gld or renamed tickers)
                        hops = 0
                        cur_url = url
                        while r.status_code in (301, 302, 307, 308) and hops < 2:
                            loc = r.headers.get("location")
                            if not loc:
                                break
                            nxt = urljoin(cur_url, loc)
                            sp = urlsplit(nxt)
                            if sp.scheme != "https" or sp.hostname != host:
                                break
                            cur_url = nxt
                            final_public = nxt
                            r = self.client.get(
                                nxt,
                                headers=headers,
                                **({"timeout": timeout} if timeout is not None else {}),
                            )
                            hops += 1
                    except httpx.HTTPError:
                        if host == "fred.stlouisfed.org":
                            self.errors["host:" + host] = (
                                time.monotonic() + 20,
                                "FRED 公开源连接超时（20秒冷却中）",
                            )
                        raise Unavailable("网络异常或请求超时") from None
                    if r.status_code == 429:
                        with self.pace_lock:
                            self.next[group] = max(self.next[group], time.monotonic() + 1)
                        if host == "query1.finance.yahoo.com":
                            self.errors["host:" + host] = (
                                time.monotonic() + 60,
                                "Yahoo 触发限流（60秒冷却中）",
                            )
                        raise Unavailable("HTTP 429 限流，稍后重试")
                    if r.status_code >= 500 and not attempt:
                        time.sleep(1.5)
                        continue
                    if r.status_code == 404:
                        if "/etf/" in final_public:
                            raise Unavailable(
                                "该标的为 ETF 基金，无传统上市公司财报或盈利预期"
                            )
                        raise Unavailable(
                            "HTTP 404，未找到该股票代码或目标页面不存在（请核对代码是否正确）"
                        )
                    if r.status_code == 402:
                        raise Unavailable(
                            "HTTP 402，当前 API 免费套餐未包含该标的或接口（如 FMP 免费版仅开放部分白名单股票，可改看公开财报摘要或升级套餐）"
                        )
                    if r.status_code in (401, 403):
                        raise Unavailable(
                            f"HTTP {r.status_code}，{key or 'API'} 密钥无效或无访问权限，请检查密钥"
                        )
                    if r.status_code == 400 and key:
                        raise Unavailable(
                            f"HTTP 400，{key} 无效或格式错误，请检查密钥"
                        )
                    if r.status_code != 200:
                        raise Unavailable(f"HTTP {r.status_code}，数据源暂不可用")
                    break
                if key and cfg.credentials[key].encode() in r.content:
                    raise Unavailable("接口返回异常")
                try:
                    if not r.content or (valid and not valid(r)):
                        raise ValueError
                except (KeyError, TypeError, ValueError, IndexError):
                    raise Unavailable(
                        "没有可用记录，请检查接口权限或股票代码"
                    ) from None
                at = time.time()
                with sqlite3.connect(self.path) as db:
                    db.execute(
                        "INSERT OR REPLACE INTO responses VALUES (?,?,?)",
                        (public, at, r.content),
                    )
                return pack(at, r.content, "新抓取", final_url=final_public)
            except Unavailable as exc:
                self.errors[public] = (time.monotonic() + 90, str(exc))
                if old:
                    stale_ok = bool(old[1])
                    if stale_ok and valid is not None:
                        try:
                            stale_ok = bool(valid(_CachedResponse(old[1])))
                        except Exception:
                            stale_ok = False
                    if stale_ok:
                        return pack(*old, "过期缓存", str(exc))
                    with sqlite3.connect(self.path) as db:
                        db.execute("DELETE FROM responses WHERE url=?", (public,))
                raise
