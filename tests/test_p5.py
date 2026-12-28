import json
import sqlite3
import threading
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer

import httpx
import numpy as np
import pandas as pd
import pytest

import p1
from src.analysis.service import analyze
from src.config import load
from src.providers.base import SourceMeta
from src.providers.market import Market
from src.storage.cache import Cache, Unavailable
from src.storage.db import database


def test_dynamic_cusip_lookup_and_unlisted(tmp_path):
    cfg = load(tmp_path)

    def handler(req):
        q = req.url.params.get("q")
        if q == "MSFT":
            html = (
                '<a href="/cusip/99QAOKLAT">CALL MSFT - OPTION</a>'
                '<a href="/cusip/594918104">MSFT - Microsoft Corporation 594918104 - COM</a>'
            )
            return httpx.Response(200, text=html)
        return httpx.Response(200, text="<html>13f.info no match</html>")

    cache = Cache(tmp_path / "cache.sqlite3", httpx.MockTransport(handler))
    assert Market(cfg, cache, "NVDA").resolve_cusip() == "67066G104"
    assert Market(cfg, cache, "MSFT").resolve_cusip() == "594918104"
    with pytest.raises(Unavailable, match="CUSIP"):
        Market(cfg, cache, "RAREOTC").resolve_cusip()


def test_portfolio_skips_short_and_missing_tickers(tmp_path, monkeypatch):
    cfg = load(tmp_path)
    cache = Cache(tmp_path / "cache.sqlite3")
    meta = SourceMeta("Yahoo Finance", datetime(2026, 12, 28, tzinfo=UTC), "https://example.org", "test", False)
    rng = np.random.default_rng(7)
    dates_full = pd.bdate_range("2026-09-01", periods=45).strftime("%Y-%m-%d").tolist()

    def fake_prices(self):
        if self.symbol == "BADX":
            raise Unavailable("查无此股")
        if self.symbol == "NEWIPO":
            vals = [10.0 + i * 0.1 for i in range(8)]
            return pd.DataFrame({"日期": dates_full[-8:], "收盘": vals, "复权收盘": vals}), meta
        vals = (100 * (1 + rng.normal(0, 0.015, 45)).cumprod()).tolist()
        return pd.DataFrame({"日期": dates_full, "收盘": vals, "复权收盘": vals}), meta

    monkeypatch.setattr("src.providers.market.Market.prices", fake_prices)
    res = analyze(cache, cfg, {"module": "portfolio", "symbols": "NVDA,AAPL,NEWIPO,BADX", "method": "risk"})
    assert res["data"]["symbols"] == ["NVDA", "AAPL"]
    assert "totalReturn" in res["data"] and "equalReturn" in res["data"]
    assert len(res["data"]["nav"]) == len(res["data"]["dates"]) == len(res["data"]["equalNav"])
    assert len(res["data"]["individualReturn"]) == 2
    assert res["data"]["mdd"] <= 0
    assert any("NEWIPO" in w for w in res["warnings"])
    assert any("BADX" in w for w in res["warnings"])


def test_fuzzy_symbol_search_cn_en_typo(tmp_path):
    from src.providers.symbols import search_symbols

    assert search_symbols("英伟达", root=tmp_path)[0]["symbol"] == "NVDA"
    assert search_symbols("台积电", root=tmp_path)[0]["symbol"] == "TSM"
    assert search_symbols("broadcom", root=tmp_path)[0]["symbol"] == "AVGO"
    # Typo tolerance ("nvad" -> NVDA, "aple" -> AAPL)
    typo_nv = search_symbols("nvad", root=tmp_path)
    assert any(r["symbol"] == "NVDA" and "猜你想搜" in r["reason"] for r in typo_nv)
    typo_aa = search_symbols("aple", root=tmp_path)
    assert any(r["symbol"] == "AAPL" for r in typo_aa)


def test_finbert_first_run_auto_download(tmp_path):
    from src.analysis.sentiment import ensure_model

    calls = []

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(200, content=b"stub-model-bytes")

    folder = tmp_path / "finbert"
    ensure_model(folder, transport=httpx.MockTransport(handler))
    assert len(calls) == 3
    assert (folder / "model.onnx").read_bytes() == b"stub-model-bytes"
    # Second call should use existing files with zero HTTP requests
    ensure_model(folder, transport=httpx.MockTransport(lambda req: pytest.fail("should not download twice")))
    from src.analysis.sentiment import model_status

    st = model_status(folder)
    assert st["state"] == "ready" and st["percent"] == 100.0


def test_query_berkshire_diff_end_to_end(tmp_path):
    from src.config import save_credentials

    save_credentials({"SEC_USER_AGENT": "Test App test@example.org"}, root=tmp_path)
    cfg = load(tmp_path)
    with database(cfg.db):
        pass

    def handler(req):
        u = str(req.url)
        if u.endswith("CIK0001067983.json"):
            return httpx.Response(
                200,
                json={
                    "filings": {
                        "recent": {
                            "form": ["13F-HR", "13F-HR"],
                            "primaryDocument": ["primary.xml", "primary.xml"],
                            "accessionNumber": ["0001-02", "0001-01"],
                            "reportDate": ["2026-09-30", "2026-06-30"],
                            "filingDate": ["2026-11-14", "2026-08-14"],
                        }
                    }
                },
            )
        if u.endswith("index.json"):
            return httpx.Response(200, json={"directory": {"item": [{"name": "infotable.xml"}]}})
        if "000102/infotable.xml" in u:
            return httpx.Response(
                200,
                text='<informationTable xmlns="urn:t"><infoTable><nameOfIssuer>APPLE INC</nameOfIssuer><cusip>037833100</cusip><value>25000</value><shrsOrPrnAmt><sshPrnamt>120</sshPrnamt></shrsOrPrnAmt></infoTable></informationTable>',
            )
        return httpx.Response(
            200,
            text='<informationTable xmlns="urn:t"><infoTable><nameOfIssuer>APPLE INC</nameOfIssuer><cusip>037833100</cusip><value>20000</value><shrsOrPrnAmt><sshPrnamt>100</sshPrnamt></shrsOrPrnAmt></infoTable></informationTable>',
        )

    cache = Cache(tmp_path / "cache.sqlite3", httpx.MockTransport(handler))
    out = p1.query(cache, cfg, "NVDA", "berkshire_diff")
    assert out["rows"][0]["变动类型"] == "增持"
    assert out["rows"][0]["股数变动"] == 20
    assert out["rows"][0]["本期截止"] == "2026-09-30"
    assert out["rows"][0]["上期截止"] == "2026-06-30"


def test_offline_degrades_to_stale_cache(tmp_path):
    cfg = load(tmp_path)
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, text="<table><tr><td>ok</td></tr></table>")
        raise httpx.ConnectError("offline")

    cache = Cache(tmp_path / "cache.sqlite3", httpx.MockTransport(handler))
    _, meta1, state1, _ = cache.get(cfg, "Test", "https://example.org/data", 3600, valid=lambda r: "ok" in r.text)
    assert not meta1.stale and state1 == "新抓取"

    with sqlite3.connect(cache.path) as db:
        db.execute("UPDATE responses SET at=1")
    cache.next.clear()
    body, meta2, state2, err = cache.get(cfg, "Test", "https://example.org/data", 3600, valid=lambda r: "ok" in r.text)
    assert b"ok" in body and meta2.stale and err


def test_http_server_security_and_p4_endpoints(tmp_path, monkeypatch):
    cfg = load(tmp_path)
    with database(cfg.db):
        pass
    monkeypatch.setattr("src.storage.watchlist.ROOT", tmp_path)
    monkeypatch.setattr("src.scheduler.ROOT", tmp_path)
    monkeypatch.setattr("src.analysis.report.ROOT", tmp_path)
    monkeypatch.setattr(p1, "load", lambda: load(tmp_path))

    server = ThreadingHTTPServer(("127.0.0.1", 0), p1.Handler)
    server.cache = Cache(tmp_path / "cache.sqlite3")
    port = server.server_address[1]
    origin = f"http://127.0.0.1:{port}"
    monkeypatch.setattr(p1, "ORIGIN", origin)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=origin, timeout=5, trust_env=False) as client:
            home = client.get("/")
            assert home.status_code == 200
            assert "default-src 'self'" in home.headers["Content-Security-Policy"]

            an = client.get("/analysis")
            assert an.status_code == 200 and "美股投研终端" in an.text

            st = client.get("/status").json()
            tok = st["token"]

            # CSRF check without X-Panel token
            denied = client.post("/watchlist", json={"symbols": ["NVDA", "MSFT"]}, headers={"Origin": origin})
            assert denied.status_code == 403

            # Valid watchlist update
            saved = client.post(
                "/watchlist",
                json={"symbols": ["nvda", "msft"]},
                headers={"Origin": origin, "X-Panel": tok},
            )
            assert saved.status_code == 200 and saved.json()["symbols"] == ["NVDA", "MSFT"]
            assert client.get("/watchlist").json()["symbols"] == ["NVDA", "MSFT"]

            # Automation snapshot returns all 5 jobs
            auto = client.get("/automation").json()
            assert len(auto["jobs"]) == 5 and auto["watchlist"] == ["NVDA", "MSFT"]

            # Path traversal blocked on /report
            trav = client.get("/report", params={"name": "../.env"})
            assert trav.status_code == 404

            # Invalid ticker returns clean error JSON
            bad = client.post(
                "/analysis",
                json={"module": "backtest", "symbol": "BAD TICKER!"},
                headers={"Origin": origin, "X-Panel": tok},
            )
            assert bad.status_code == 200 and "error" in bad.json()
    finally:
        server.shutdown()
        server.server_close()
