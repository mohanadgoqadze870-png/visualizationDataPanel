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

    assert search_symbols("英伟达", root=tmp_path, allow_remote=False)[0]["symbol"] == "NVDA"
    assert search_symbols("台积电", root=tmp_path, allow_remote=False)[0]["symbol"] == "TSM"
    assert search_symbols("spacex", root=tmp_path, allow_remote=False)[0]["symbol"] == "SPCX"
    assert search_symbols("broadcom", root=tmp_path, allow_remote=False)[0]["symbol"] == "AVGO"
    # Typo tolerance ("nvad" -> NVDA, "aple" -> AAPL)
    typo_nv = search_symbols("nvad", root=tmp_path, allow_remote=False)
    assert any(r["symbol"] == "NVDA" and "猜你想搜" in r["reason"] for r in typo_nv)
    typo_aa = search_symbols("aple", root=tmp_path, allow_remote=False)
    assert any(r["symbol"] == "AAPL" for r in typo_aa)


def test_finbert_first_run_auto_download(tmp_path):
    from src.analysis.sentiment import ensure_model, model_status

    calls = []
    stub_cfg = json.dumps({"model_type": "bert", "id2label": {"0": "positive"}}).encode()
    stub_tok = json.dumps({"version": "1.0", "model": {"type": "WordPiece", "vocab": {"[UNK]": 0}}}).encode()
    stub_onnx = b"\x08\x07\x12\x07pytorch" + b"\x01" * 200
    small_limits = {"config.json": 10, "tokenizer.json": 10, "model.onnx": 50}

    def handler(req):
        u = str(req.url)
        calls.append(u)
        if u.endswith("config.json"):
            return httpx.Response(200, content=stub_cfg)
        if u.endswith("tokenizer.json"):
            return httpx.Response(200, content=stub_tok)
        return httpx.Response(200, content=stub_onnx)

    folder = tmp_path / "finbert"
    ensure_model(folder, transport=httpx.MockTransport(handler), min_sizes=small_limits)
    assert len(calls) == 3
    assert (folder / "model.onnx").read_bytes() == stub_onnx
    # Second call should use existing valid files with zero HTTP requests
    ensure_model(
        folder,
        transport=httpx.MockTransport(lambda req: pytest.fail("should not download twice")),
        min_sizes=small_limits,
    )
    # Real production thresholds reject tiny stubs -> must NOT falsely claim ready
    st = model_status(folder)
    assert st["state"] == "error" and "损坏" in st["error"]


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

            # Invalid ticker returns HTTP 400 with clean error JSON
            bad = client.post(
                "/analysis",
                json={"module": "backtest", "symbol": "BAD TICKER!"},
                headers={"Origin": origin, "X-Panel": tok},
            )
            assert bad.status_code == 400 and bad.json()["code"] == "invalid_request"

            # Missing API key returns HTTP 400 with code=missing_key
            nokey = client.post(
                "/data",
                json={"symbol": "NVDA", "field": "fmp"},
                headers={"Origin": origin, "X-Panel": tok},
            )
            assert nokey.status_code == 400 and nokey.json()["code"] == "missing_key"
    finally:
        server.shutdown()
        server.server_close()


def test_backtest_entry_fee_and_exact_cost_scenarios():
    from src.analysis import backtest

    idx = pd.bdate_range("2026-10-01", periods=50)
    prices = pd.Series(np.linspace(100.0, 150.0, 50), index=idx)

    r0 = backtest.simulate(prices, 5, 15, fee_bps=0.0)
    r10 = backtest.simulate(prices, 5, 15, fee_bps=10.0)
    r25 = backtest.simulate(prices, 5, 15, fee_bps=25.0)

    # First-day entry commission must NOT be cancelled out by day-0 NAV denominator
    assert r0["trades"] == 1
    assert r0["total"] > r10["total"] > r25["total"]
    assert r10["strategy"][0] < 100.0 and r25["strategy"][0] < r10["strategy"][0]

    # Cost scenarios table must exactly match re-running with each fee rate
    by_fee = {sc["feeBps"]: sc for sc in r10["costScenarios"]}
    assert by_fee[0.0]["total"] == pytest.approx(r0["total"], abs=1e-3)
    assert by_fee[0.0]["mdd"] == pytest.approx(r0["mdd"], abs=1e-3)
    assert by_fee[10.0]["total"] == pytest.approx(r10["total"], abs=1e-3)
    assert by_fee[10.0]["mdd"] == pytest.approx(r10["mdd"], abs=1e-3)
    assert by_fee[25.0]["total"] == pytest.approx(r25["total"], abs=1e-3)
    assert by_fee[25.0]["mdd"] == pytest.approx(r25["mdd"], abs=1e-3)


def test_form4_and_insiders_90d_window_and_multi_filing(tmp_path):
    from datetime import date
    from src.config import save_credentials
    from src.providers.edgar import Edgar

    as_of = date(2026, 12, 28)

    # 1. Finviz insiders must strictly exclude trades older than 90 days (e.g. Feb 18 '26 Buy)
    finviz_html = """<html><table class="snapshot-table2"></table><table>
    <tr class="fv-insider-row"><td>Old Buyer</td><td>Director</td><td>Feb 18 '26</td><td>Buy</td><td>$400</td><td>100</td><td>$40,000</td><td>100</td><td><a href="https://www.sec.gov/Archives/edgar/data/789019/1/xslF345X05/a.xml">Feb 19</a></td></tr>
    <tr class="fv-insider-row"><td>Recent Seller 1</td><td>EVP</td><td>Nov 10 '26</td><td>Sale</td><td>$450</td><td>200</td><td>$90,000</td><td>500</td><td><a href="https://www.sec.gov/Archives/edgar/data/789019/2/xslF345X05/b.xml">Nov 11</a></td></tr>
    <tr class="fv-insider-row"><td>Recent Seller 2</td><td>CFO</td><td>Oct 13 '26</td><td>Sale</td><td>$440</td><td>300</td><td>$132,000</td><td>400</td><td><a href="https://www.sec.gov/Archives/edgar/data/789019/3/xslF345X05/c.xml">Oct 14</a></td></tr>
    <tr class="fv-insider-row"><td>Proposed One</td><td>CEO</td><td>Dec 10 '26</td><td>Proposed Sale</td><td>$460</td><td>500</td><td>$230,000</td><td>1000</td><td><a href="https://www.sec.gov/Archives/edgar/data/789019/4/xslF345X05/d.xml">Dec 11</a></td></tr>
    </table></html>"""
    cfg = load(tmp_path)
    cache = Cache(tmp_path / "c1.sqlite3", httpx.MockTransport(lambda req: httpx.Response(200, text=finviz_html)))
    df, _ = Market(cfg, cache, "MSFT").insiders(days=90, as_of=as_of)
    assert len(df) == 2
    assert set(df["日期"]) == {"2026-11-10", "2026-10-13"}
    assert df.attrs["excluded_old"] == 1 and df.attrs["coverage"] == "excerpt"

    # Verified empty when all records are outside 90 days (must NOT raise Unavailable)
    old_only_html = """<html><table class="snapshot-table2"></table><table>
    <tr class="fv-insider-row"><td>Old Buyer</td><td>Director</td><td>Feb 18 '26</td><td>Buy</td><td>$400</td><td>100</td><td>$40,000</td><td>100</td><td><a href="https://www.sec.gov/Archives/edgar/data/789019/1/xslF345X05/a.xml">Feb 19</a></td></tr>
    </table></html>"""
    cache2 = Cache(tmp_path / "c2.sqlite3", httpx.MockTransport(lambda req: httpx.Response(200, text=old_only_html)))
    df_empty, _ = Market(cfg, cache2, "MSFT").insiders(days=90, as_of=as_of)
    assert df_empty.empty and df_empty.attrs["excluded_old"] == 1

    # 2. SEC Edgar.form4() must aggregate ALL filings in the 90-day window and skip older filings
    save_credentials({"SEC_USER_AGENT": "Test App test@example.org"}, root=tmp_path)
    cfg = load(tmp_path)
    with database(cfg.db):
        pass

    def sec_handler(req):
        u = str(req.url)
        if "CIK0000320193.json" in u:
            return httpx.Response(
                200,
                json={
                    "filings": {
                        "recent": {
                            "form": ["4", "4", "4"],
                            "primaryDocument": ["f1.xml", "f2.xml", "old.xml"],
                            "accessionNumber": ["0001-01", "0001-02", "0001-03"],
                            "reportDate": ["2026-12-10", "2026-11-05", "2026-02-18"],
                            "filingDate": ["2026-12-11", "2026-11-06", "2026-02-19"],
                        }
                    }
                },
            )
        if u.endswith("f1.xml"):
            return httpx.Response(
                200,
                text='<ownershipDocument><reportingOwner><reportingOwnerId><rptOwnerCik>1</rptOwnerCik><rptOwnerName>Alice</rptOwnerName></reportingOwnerId><reportingOwnerRelationship><officerTitle>CEO</officerTitle></reportingOwnerRelationship></reportingOwner><nonDerivativeTransaction><transactionDate><value>2026-12-10</value></transactionDate><transactionCoding><transactionCode>S</transactionCode></transactionCoding><transactionAmounts><transactionShares><value>100</value></transactionShares><transactionPricePerShare><value>200</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction></ownershipDocument>',
            )
        if u.endswith("f2.xml"):
            return httpx.Response(
                200,
                text='<ownershipDocument><reportingOwner><reportingOwnerId><rptOwnerCik>2</rptOwnerCik><rptOwnerName>Bob</rptOwnerName></reportingOwnerId><reportingOwnerRelationship><isDirector>1</isDirector></reportingOwnerRelationship></reportingOwner><nonDerivativeTransaction><transactionDate><value>2026-11-05</value></transactionDate><transactionCoding><transactionCode>P</transactionCode></transactionCoding><transactionAmounts><transactionShares><value>50</value></transactionShares><transactionPricePerShare><value>190</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction></ownershipDocument>',
            )
        pytest.fail(f"should not fetch old Form 4 outside 90d window: {u}")

    sec_cache = Cache(tmp_path / "sec.sqlite3", httpx.MockTransport(sec_handler))
    df_sec, _ = Edgar(cfg, sec_cache, "AAPL").form4(days=90, as_of=as_of)
    assert len(df_sec) == 2
    assert df_sec["日期"].tolist() == ["2026-12-10", "2026-11-05"]
    assert set(df_sec["姓名"]) == {"Alice", "Bob"}
    assert df_sec.attrs["coverage"] == "sec_official" and df_sec.attrs["filings_checked"] == 2


def test_diff_13f_missing_shares_not_classified_as_exit():
    from src.providers.edgar import diff_13f

    prev = [
        {"公司": "TEST CORP", "CUSIP": "123456789", "数量": "100", "申报市值（美元）": "10000", "期权": None},
    ]
    curr_missing = [
        {"公司": "TEST CORP", "CUSIP": "123456789", "数量": None, "申报市值（美元）": "10000", "期权": None},
    ]
    out = diff_13f(curr_missing, prev)
    assert len(out) == 1
    assert out[0]["变动类型"] == "数据缺失"
    assert out[0]["本期股数"] is None
    assert out[0]["股数变动"] is None
    assert out[0]["变动比例(%)"] is None


@pytest.mark.parametrize("misaligned_pos", [0, 1, 2])
def test_portfolio_overlap_drop_does_not_crash_in_any_position(tmp_path, monkeypatch, misaligned_pos):
    cfg = load(tmp_path)
    cache = Cache(tmp_path / "cache.sqlite3")
    meta = SourceMeta("Yahoo Finance", datetime(2026, 12, 28, tzinfo=UTC), "https://example.org", "test", False)
    rng = np.random.default_rng(42)

    dates_main = pd.bdate_range("2026-09-01", periods=40).strftime("%Y-%m-%d").tolist()
    # 21-day series with only 5 days overlapping dates_main
    dates_odd = pd.bdate_range("2026-08-10", periods=21).strftime("%Y-%m-%d").tolist()

    order = ["AAA", "BBB"]
    order.insert(misaligned_pos, "ODD")

    def fake_prices(self):
        d = dates_odd if self.symbol == "ODD" else dates_main
        vals = (100 * (1 + rng.normal(0, 0.015, len(d))).cumprod()).tolist()
        return pd.DataFrame({"日期": d, "收盘": vals, "复权收盘": vals}), meta

    monkeypatch.setattr("src.providers.market.Market.prices", fake_prices)
    res = analyze(cache, cfg, {"module": "portfolio", "symbols": ",".join(order), "method": "equal"})
    assert res["data"]["symbols"] == ["AAA", "BBB"]
    assert any("ODD" in w for w in res["warnings"])


def test_parquet_incremental_merge_preserves_history(tmp_path):
    cfg = load(tmp_path)
    d1 = pd.bdate_range("2026-08-01", periods=25)
    d2 = pd.bdate_range("2026-08-20", periods=25)

    def make_yahoo_payload(dates):
        return {
            "chart": {
                "result": [
                    {
                        "timestamp": [int(pd.Timestamp(d, tz="UTC").timestamp()) for d in dates],
                        "indicators": {
                            "quote": [
                                {
                                    "open": [100.0] * len(dates),
                                    "high": [105.0] * len(dates),
                                    "low": [95.0] * len(dates),
                                    "close": [102.0] * len(dates),
                                    "volume": [1000] * len(dates),
                                }
                            ],
                            "adjclose": [{"adjclose": [102.0] * len(dates)}],
                        },
                    }
                ]
            }
        }

    c1 = Cache(tmp_path / "m1.sqlite3", httpx.MockTransport(lambda req: httpx.Response(200, json=make_yahoo_payload(d1))))
    df1, _ = Market(cfg, c1, "NVDA").prices()
    assert len(df1) == 25

    c2 = Cache(tmp_path / "m2.sqlite3", httpx.MockTransport(lambda req: httpx.Response(200, json=make_yahoo_payload(d2))))
    df2, _ = Market(cfg, c2, "NVDA").prices()
    expected_total = len(set(d1.strftime("%Y-%m-%d")) | set(d2.strftime("%Y-%m-%d")))
    assert len(df2) == expected_total and expected_total > 25


def test_llm_summary_truncation_preserves_sources(tmp_path):
    from src.analysis import llm_summary
    from src.config import save_credentials

    save_credentials({"OLLAMA_API_KEY": "dummy_key"}, root=tmp_path)
    cfg = load(tmp_path)
    tail = "\n## 六、数据来源与时效标注（SourceMeta）\n| 来源 | 标的 |\n|---|---|\n| SEC EDGAR | NVDA |\n"
    long_md = "# 日报\n" + ("数据行 NVDA $140\n" * 1200) + tail
    captured = {}

    def handler(req):
        captured["body"] = json.loads(req.content.decode())
        return httpx.Response(200, json={"choices": [{"message": {"content": "摘要OK"}}]})

    res = llm_summary.summarize(long_md, cfg, transport=httpx.MockTransport(handler))
    assert res.status == "ok"
    sent_text = captured["body"]["messages"][1]["content"]
    assert "SEC EDGAR" in sent_text and "数据来源与时效标注" in sent_text


def test_report_excludes_old_insider_buy_from_signals(tmp_path, monkeypatch):
    from datetime import date
    from src.analysis import report
    from src.storage.watchlist import save_watchlist

    cfg = load(tmp_path)
    save_watchlist(["MSFT"], tmp_path)
    cache = Cache(tmp_path / "cache.sqlite3")
    meta = SourceMeta("Fixture", datetime(2026, 12, 28, tzinfo=UTC), "https://example.org", "测试许可", False)
    dates = pd.bdate_range("2026-10-01", periods=30).strftime("%Y-%m-%d").tolist()

    monkeypatch.setattr(
        "src.providers.market.Market.prices",
        lambda self: (pd.DataFrame({"日期": dates, "收盘": [400.0 + i for i in range(30)], "复权收盘": [400.0 + i for i in range(30)]}), meta),
    )
    monkeypatch.setattr(
        "src.analysis.peers.statistics",
        lambda m: ({"symbol": m.symbol, "pe": 30.0, "forward": 25.0, "ps": 12.0, "roe": 35.0, "margin": 35.0, "change": 5.0, "fcf": 10.0, "eps": 12.0}, meta),
    )
    monkeypatch.setattr(
        "src.providers.market.Market.news",
        lambda self: (pd.DataFrame({"新闻标题": ["Steady cloud growth reported."], "原文": ["https://example.org/n"]}), meta),
    )
    monkeypatch.setattr(
        "src.providers.market.Market.insiders",
        lambda self, **kw: (
            pd.DataFrame(
                [
                    {"日期": "2026-02-18", "姓名": "Old Buyer", "交易": "Buy", "股数": "100", "每股美元": "$400", "身份": "Director"},
                    {"日期": "2026-11-10", "姓名": "Recent Seller", "交易": "Sale", "股数": "200", "每股美元": "$450", "身份": "EVP"},
                ]
            ),
            meta,
        ),
    )
    monkeypatch.setattr("src.providers.market.Market.holders", lambda self: (_ for _ in ()).throw(Unavailable("no 13f")))
    monkeypatch.setattr("src.analysis.macro.series_data", lambda m, k: (_ for _ in ()).throw(Unavailable("no macro")))

    res = report.generate_watchlist_report(cache, cfg, report_date=date(2026, 12, 28), include_ai=False)
    assert "内部人主动买入" not in res.markdown
    assert "0买 / 1卖" in res.markdown
    assert "2026-02-18" not in res.markdown
    assert "美股最新已收盘交易日" in res.markdown


def test_stale_yahoo_cache_falls_back_to_fresh_stock_analysis(tmp_path):
    cfg = load(tmp_path)
    ts_old = int(pd.Timestamp("2026-12-24", tz="UTC").timestamp())
    yahoo_day1 = {
        "chart": {
            "result": [
                {
                    "timestamp": [ts_old],
                    "indicators": {
                        "quote": [{"open": [135.0], "high": [138.0], "low": [134.0], "close": [137.0], "volume": [1000]}],
                        "adjclose": [{"adjclose": [137.0]}],
                    },
                }
            ]
        }
    }
    sa_day2_html = """<html><table>
    <tr><th>Date</th><th>Open</th><th>High</th><th>Low</th><th>Close</th><th>Adj. Close</th><th>Change</th><th>Volume</th></tr>
    <tr><td>Dec 28, 2026</td><td>140.0</td><td>142.0</td><td>139.0</td><td>141.85</td><td>141.85</td><td>+3.5%</td><td>1,200</td></tr>
    <tr><td>Dec 24, 2026</td><td>135.0</td><td>138.0</td><td>134.0</td><td>137.00</td><td>137.00</td><td>+1.0%</td><td>1,000</td></tr>
    </table></html>"""

    day2 = {"active": False}

    def handler(req):
        if "query1.finance.yahoo.com" in str(req.url):
            if not day2["active"]:
                return httpx.Response(200, json=yahoo_day1)
            return httpx.Response(429)
        return httpx.Response(200, text=sa_day2_html)

    cache = Cache(tmp_path / "cache.sqlite3", httpx.MockTransport(handler))
    df1, meta1 = Market(cfg, cache, "NVDA").prices()
    assert meta1.source == "Yahoo Finance" and df1["日期"].max() == "2026-12-24"

    # Expire Day-1 Yahoo cache and simulate Day-2 Yahoo 429
    with sqlite3.connect(cache.path) as db:
        db.execute("UPDATE responses SET at=1")
    cache.next.clear()
    day2["active"] = True

    df2, meta2 = Market(cfg, cache, "NVDA").prices()
    assert meta2.source == "Stock Analysis" and not meta2.stale
    assert df2["日期"].max() == "2026-12-28"


def test_force_refresh_bypasses_ttl_and_error_cooldown(tmp_path):
    cfg = load(tmp_path)
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(200, text=f"v{calls['n']}")

    cache = Cache(tmp_path / "cache.sqlite3", httpx.MockTransport(handler))
    b1, _, s1, _ = cache.get(cfg, "Test", "https://example.org/item", 3600)
    assert b1 == b"v1" and s1 == "新抓取"
    b2, _, s2, _ = cache.get(cfg, "Test", "https://example.org/item", 3600)
    assert b2 == b"v1" and s2 == "缓存"
    with cache.force_refresh(True):
        b3, _, s3, _ = cache.get(cfg, "Test", "https://example.org/item", 3600)
    assert b3 == b"v2" and s3 == "新抓取"


def test_scheduler_catch_up_after_overnight_sleep(tmp_path, monkeypatch):
    from src import scheduler

    cfg = load(tmp_path)
    ran_calls = []

    def stub(name):
        def _fn(c=None, cache=None, **kw):
            ran_calls.append(name)
            return scheduler._record_run(cfg.root, name, "ok", f"{name} ok")
        return _fn

    monkeypatch.setattr(scheduler, "job_market_update", stub("market_update"))
    monkeypatch.setattr(scheduler, "job_form4_update", stub("form4_update"))
    monkeypatch.setattr(scheduler, "job_daily_report", stub("daily_report"))

    # Simulate Day-2 Beijing 10:30 AM = 2026-12-29 02:30 UTC (after Monday 2026-12-28 17:15 ET)
    now_day2 = datetime(2026, 12, 29, 2, 30, tzinfo=UTC)
    slot = scheduler.last_post_close_slot(now_day2)
    assert slot == datetime(2026, 12, 28, 22, 15, tzinfo=UTC)

    ran1 = scheduler.catch_up_missed_jobs(cfg, Cache(tmp_path / "c.sqlite3"), now=now_day2)
    assert ran1 == ["market_update", "form4_update", "daily_report"]
    # Second check right after should NOT re-run
    ran2 = scheduler.catch_up_missed_jobs(cfg, Cache(tmp_path / "c.sqlite3"), now=now_day2)
    assert ran2 == []


def test_news_extracts_publish_timestamp_and_outlet(tmp_path):
    cfg = load(tmp_path)
    finviz_html = """<html><table class="snapshot-table2"></table>
    <table id="news-table">
      <tr><td>Today 08:55PM</td><td><a class="tab-link-news" href="https://example.org/n1">First headline</a><div class="news-link-right"><span>(MarketWatch)</span></div></td></tr>
      <tr><td>09:15AM</td><td><a class="tab-link-news" href="https://example.org/n2">Second same-day headline</a><div class="news-link-right"><span>(Yahoo Finance)</span></div></td></tr>
      <tr><td>Dec-26-26 04:04PM</td><td><a class="tab-link-news" href="https://example.org/n3">Older headline</a><div class="news-link-right"><span>(WSJ)</span></div></td></tr>
    </table></html>"""
    cache = Cache(tmp_path / "news.sqlite3", httpx.MockTransport(lambda req: httpx.Response(200, text=finviz_html)))
    df, meta = Market(cfg, cache, "NVDA").news()
    assert len(df) == 3
    from zoneinfo import ZoneInfo

    today_et = meta.fetched_at.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    assert df["发布时间"].tolist() == [
        f"{today_et} 20:55 ET",
        f"{today_et} 09:15 ET",
        "2026-12-26 16:04 ET",
    ]
    assert df["媒体"].tolist() == ["MarketWatch", "Yahoo Finance", "WSJ"]


def test_fred_host_fast_fail_prevents_4x_timeout(tmp_path):
    cfg = load(tmp_path)
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        raise httpx.ReadTimeout("simulated FRED timeout")

    cache = Cache(tmp_path / "fred.sqlite3", httpx.MockTransport(handler))
    with pytest.raises(Unavailable, match="未能读取 FRED"):
        analyze(cache, cfg, {"module": "macro", "symbol": "NVDA"})
    # Host cooldown ensures only the first FRED request waits for timeout; the other 3 fail fast
    assert calls["n"] == 1


def test_stale_finviz_news_switches_to_newer_stockanalysis_news(tmp_path):
    cfg = load(tmp_path)
    stale_finviz = """<html><table class="snapshot-table2"></table>
    <table id="news-table">
      <tr><td>Dec-01-25 08:50AM</td><td><a class="tab-link-news" href="https://example.org/old">Very old headline</a><div class="news-link-right"><span>(OldWire)</span></div></td></tr>
    </table></html>"""
    fresh_sa = """<html><div><div>
      <h3><a href="https://www.nasdaq.com/articles/bidu-fresh">Fresh Baidu repurchase update</a></h3>
      <div>2 days ago - Nasdaq</div>
    </div></div></html>"""

    def handler(req):
        if "finviz.com" in str(req.url):
            return httpx.Response(200, text=stale_finviz)
        return httpx.Response(200, text=fresh_sa)

    cache = Cache(tmp_path / "news_fb.sqlite3", httpx.MockTransport(handler))
    df, meta = Market(cfg, cache, "BIDU").news()
    assert meta.source == "Stock Analysis"
    assert df["新闻标题"].iloc[0] == "Fresh Baidu repurchase update"
    assert df["媒体"].iloc[0] == "Nasdaq"


def test_scheduler_run_with_retry_recovers_from_transient_error(tmp_path, monkeypatch):
    from src import scheduler

    cfg = load(tmp_path)
    attempts = {"n": 0}

    def flaky(cfg=None, cache=None):
        attempts["n"] += 1
        st = "error" if attempts["n"] == 1 else "ok"
        return scheduler._record_run(cfg.root, "form4_update", st, f"try {attempts['n']}")

    monkeypatch.setitem(scheduler.JOB_FUNCS, "form4_update", flaky)
    entry = scheduler.run_with_retry("form4_update", cfg, Cache(tmp_path / "r.sqlite3"), retries=1, retry_delay=0)
    assert attempts["n"] == 2 and entry["status"] == "ok"


def test_news_translation_warning_preserves_stale_reason(tmp_path, monkeypatch):
    cfg = load(tmp_path)
    html = """<html><table class="snapshot-table2"></table>
    <table id="news-table">
      <tr><td>Today 08:55PM</td><td><a class="tab-link-news" href="https://example.org/n1">Headline one</a></td></tr>
    </table></html>"""
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, text=html)
        raise httpx.ConnectError("offline")

    cache = Cache(tmp_path / "w.sqlite3", httpx.MockTransport(handler))
    # Populate cache, then expire it so second call hits stale cache with warning
    Market(cfg, cache, "NVDA").news()
    with sqlite3.connect(cache.path) as db:
        db.execute("UPDATE responses SET at=1")
    cache.next.clear()
    monkeypatch.setattr(p1, "translate", lambda df: (_ for _ in ()).throw(RuntimeError("no translator")))
    out = p1.query(cache, cfg, "NVDA", "news")
    assert out["stale"] is True
    assert "网络异常" in out["warning"] and "本地翻译暂不可用" in out["warning"]


def test_adr_non_usd_financials_and_negative_fcf_valuation(tmp_path, monkeypatch):
    cfg = load(tmp_path)
    cny_html = """<html><p>Baidu Financials Overview Financials in millions CNY.</p>
    <table>
      <tr><th>Fiscal Year</th><th>TTM</th><th>FY 2025</th></tr>
      <tr><td>Revenue</td><td>133,000</td><td>130,000</td></tr>
      <tr><td>Net Income</td><td>10,500</td><td>9,800</td></tr>
      <tr><td>Earnings Per Share</td><td>30.20</td><td>28.10</td></tr>
    </table></html>"""
    cache = Cache(tmp_path / "bidu.sqlite3", httpx.MockTransport(lambda req: httpx.Response(200, text=cny_html)))
    df, _ = Market(cfg, cache, "BIDU").financials()
    assert df.attrs["currency"] == "CNY" and df.attrs["unit"] == "百万"
    assert "营收（百万 CNY）" in df.columns and df["营收（百万 CNY）"].iloc[0] == "133,000"
    assert "汇率" in df.attrs["warning"]

    # Valuation with negative FCF must succeed (not 503) and clearly report dcfAvailable=False
    meta = SourceMeta("Stock Analysis", datetime(2026, 12, 29, tzinfo=UTC), "https://example.org", "test", False)
    dates = pd.bdate_range("2026-10-01", periods=30).strftime("%Y-%m-%d").tolist()
    monkeypatch.setattr(
        "src.analysis.peers.statistics",
        lambda m: ({"symbol": "BIDU", "pe": 18.48, "forward": 15.16, "ps": 1.06, "roe": 2.94, "margin": 7.04, "change": -51.2, "fcf": -6.85, "eps": 3.3}, meta),
    )
    monkeypatch.setattr(
        "src.providers.market.Market.prices",
        lambda self: (pd.DataFrame({"日期": dates, "收盘": [85.0] * 30, "复权收盘": [85.0] * 30}), meta),
    )
    res = analyze(cache, cfg, {"module": "valuation", "symbol": "BIDU"})
    assert res["data"]["dcfAvailable"] is False
    assert res["data"]["value"] is None
    assert res["data"]["pe"] == 18.48 and res["data"]["fcf"] == -6.85


def test_404_error_message_distinguishes_invalid_ticker(tmp_path):
    cfg = load(tmp_path)
    cache = Cache(tmp_path / "notfound.sqlite3", httpx.MockTransport(lambda req: httpx.Response(404)))
    with pytest.raises(Unavailable, match="未找到该股票代码"):
        cache.get(cfg, "Stock Analysis", "https://stockanalysis.com/stocks/zzzzzz/history/", 3600)


def test_etf_history_redirects_from_stocks_to_etf_path(tmp_path):
    cfg = load(tmp_path)
    etf_html = """<html><table>
    <tr><th>Date</th><th>Open</th><th>High</th><th>Low</th><th>Close</th><th>Adj. Close</th><th>Change</th><th>Volume</th></tr>
    <tr><td>Dec 28, 2026</td><td>328.98</td><td>329.51</td><td>328.05</td><td>329.02</td><td>329.02</td><td>-1.03%</td><td>5,867,356</td></tr>
    </table></html>"""

    def handler(req):
        u = str(req.url)
        if "query1.finance.yahoo.com" in u:
            return httpx.Response(429)
        if "/stocks/gld/history/" in u:
            return httpx.Response(301, headers={"Location": "/etf/gld/history/"})
        if "/etf/gld/history/" in u:
            return httpx.Response(200, text=etf_html)
        return httpx.Response(404)

    cache = Cache(tmp_path / "etf.sqlite3", httpx.MockTransport(handler))
    df, meta = Market(cfg, cache, "GLD").prices()
    assert meta.source == "Stock Analysis" and "/etf/gld/history/" in meta.endpoint
    assert df["日期"].iloc[0] == "2026-12-28" and df["复权收盘"].iloc[0] == 329.02


def test_delisted_flag_etf_financials_msg_and_brk_b_finviz(tmp_path):
    cfg = load(tmp_path)

    # 1. Delisted stock (last price in 2023) must be explicitly flagged
    old_html = """<html><table>
    <tr><th>Date</th><th>Open</th><th>High</th><th>Low</th><th>Close</th><th>Adj. Close</th><th>Change</th><th>Volume</th></tr>
    <tr><td>Mar 09, 2023</td><td>176.55</td><td>177.00</td><td>105.00</td><td>106.04</td><td>106.04</td><td>-60.4%</td><td>38,000,000</td></tr>
    </table></html>"""

    def handler(req):
        u = str(req.url)
        if "query1.finance.yahoo.com" in u:
            return httpx.Response(429)
        if "/stocks/sivb/history/" in u:
            return httpx.Response(200, text=old_html)
        if "/stocks/spy/financials/" in u:
            return httpx.Response(301, headers={"Location": "/etf/spy/financials/"})
        if "/etf/spy/financials/" in u:
            return httpx.Response(404)
        if "finviz.com/stock" in u:
            assert req.url.params.get("t") == "BRK-B"
            return httpx.Response(
                200,
                text='<table class="snapshot-table2"></table><a href="screener.ashx?t=JPM,CB,PGR">Peers</a>',
            )
        return httpx.Response(404)

    cache = Cache(tmp_path / "edge.sqlite3", httpx.MockTransport(handler))
    df_old, _ = Market(cfg, cache, "SIVB").prices()
    assert df_old.attrs.get("delisted_or_halted") is True
    assert "停更" in df_old.attrs["warning"] and "退市" in df_old.attrs["warning"]

    with pytest.raises(Unavailable, match="ETF 基金"):
        Market(cfg, cache, "SPY").financials()

    df_peers, _ = Market(cfg, cache, "BRK.B").peers()
    assert df_peers["同业代码"].tolist() == ["JPM", "CB", "PGR"]


def test_concurrent_watchlist_writes_never_collide(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from src.storage.watchlist import load_watchlist, save_watchlist

    def write_one(i):
        return save_watchlist(["NVDA", f"S{i}"], tmp_path)

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(write_one, range(24)))
    assert len(results) == 24
    final = load_watchlist(tmp_path)
    assert final[0] == "NVDA" and len(final) == 2


def test_corrupted_cache_self_heals_automatically(tmp_path):
    cfg = load(tmp_path)
    good_html = """<html><p>Financials in millions USD.</p>
    <table><tr><th>Fiscal Year</th><th>FY 2026</th></tr>
    <tr><td>Revenue</td><td>100,000</td></tr></table></html>"""
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(200, text=good_html)

    cache = Cache(tmp_path / "heal.sqlite3", httpx.MockTransport(handler))
    url = "https://stockanalysis.com/stocks/nvda/financials/"
    # Seed valid cache, then corrupt cached body (keeping valid timestamp inside 6h TTL)
    df1, _ = Market(cfg, cache, "NVDA").financials()
    assert len(df1) == 1 and calls["n"] == 1
    with sqlite3.connect(cache.path) as db:
        db.execute("UPDATE responses SET body=? WHERE url=?", (b"<html><table>corrupted</table></html>", url))
    cache.next.clear()
    # Must self-heal automatically instead of returning 503 for 6 hours
    df2, _ = Market(cfg, cache, "NVDA").financials()
    assert len(df2) == 1 and calls["n"] == 2


def test_us_market_holidays_and_stale_financials_and_forecast_meta(tmp_path):
    from datetime import date
    from src.scheduler import is_us_trading_day, last_post_close_slot

    # Christmas 2026 (Fri) and New Year's Day 2027 (Fri) are US market holidays
    assert not is_us_trading_day(date(2026, 12, 25))
    assert not is_us_trading_day(date(2027, 1, 1))
    assert not is_us_trading_day(date(2026, 4, 3))  # Good Friday 2026
    assert is_us_trading_day(date(2026, 12, 24))
    # On Christmas evening ET, last_post_close_slot must step back to Dec 24
    xmas_evening = datetime(2026, 12, 25, 23, 0, tzinfo=UTC)  # 18:00 ET
    assert last_post_close_slot(xmas_evening) == datetime(2026, 12, 24, 22, 15, tzinfo=UTC)

    cfg = load(tmp_path)
    stale_fin_html = """<html><p>Financials in millions USD.</p>
    <table><tr><th>Fiscal Year</th><th>FY 2022</th></tr>
    <tr><td>Revenue</td><td>7,000</td></tr></table></html>"""
    fc_html = """<html><p>According to 31 analysts polled. Financial currency is CNY.</p>
    <table><tr><th>Revenue</th><th>2026</th></tr><tr><td>Avg</td><td>126.7B</td></tr></table>
    <table><tr><th>EPS</th><th>2026</th></tr><tr><td>Avg</td><td>34.26</td></tr></table></html>"""

    def handler(req):
        if "/financials/" in str(req.url):
            return httpx.Response(200, text=stale_fin_html)
        return httpx.Response(200, text=fc_html)

    cache = Cache(tmp_path / "meta.sqlite3", httpx.MockTransport(handler))
    df_fin, _ = Market(cfg, cache, "SIVB").financials()
    assert df_fin.attrs.get("stale_financials") is True
    assert "FY 2022" in df_fin.attrs["warning"]

    df_fc, _ = Market(cfg, cache, "BIDU").forecasts()
    assert df_fc.attrs["currency"] == "CNY" and df_fc.attrs["analysts"] == 31
    assert "CNY" in df_fc.attrs["warning"] and "31 位分析师" in df_fc.attrs["warning"]


def test_round4_relevance_preferred_dwac_fake_key_split_guard_and_model_bytes(tmp_path, monkeypatch):
    from src.analysis.sentiment import model_status
    from src.config import save_credentials

    # 1. Model status reports real non-zero on-disk byte counts when valid & ready
    mdir = tmp_path / "finbert"
    mdir.mkdir()
    (mdir / "config.json").write_text(json.dumps({"model_type": "bert", "pad": "x" * 120}), encoding="utf8")
    (mdir / "tokenizer.json").write_text(json.dumps({"version": "1.0", "model": {"pad": "x" * 10500}}), encoding="utf8")
    (mdir / "model.onnx").write_bytes(b"\x08\x07" + b"\x01" * 10_000_050)
    expected_bytes = sum((mdir / n).stat().st_size for n in ("config.json", "tokenizer.json", "model.onnx"))
    st = model_status(mdir)
    assert st["state"] == "ready" and st["downloaded"] == expected_bytes and st["total"] == expected_bytes

    # 2. Index / futures ticker gives helpful ETF hint
    cfg = load(tmp_path)
    cache = Cache(tmp_path / "r4.sqlite3")
    for sym in ("^GSPC", "GC=F"):
        with pytest.raises(Unavailable, match="暂不支持指数或期货"):
            analyze(cache, cfg, {"module": "backtest", "symbol": sym})

    # 3. Sentiment headline direct-relevance tagging & low-relevance warning
    meta = SourceMeta("Finviz", datetime(2026, 12, 29, tzinfo=UTC), "https://finviz.com", "test", False)
    fake_news_df = pd.DataFrame(
        [
            {"发布时间": "2026-12-28 10:00 ET", "媒体": "WSJ", "新闻标题": "Microsoft cloud revenue rises strongly", "原文": "https://example.org/1"},
            {"发布时间": "2026-12-28 09:00 ET", "媒体": "WSJ", "新闻标题": "Nvidia AI chips surge on data center demand", "原文": "https://example.org/2"},
            {"发布时间": "2026-12-28 08:00 ET", "媒体": "WSJ", "新闻标题": "Apple launches new iPhone model", "原文": "https://example.org/3"},
            {"发布时间": "2026-12-28 07:00 ET", "媒体": "WSJ", "新闻标题": "Marvell expands semiconductor portfolio", "原文": "https://example.org/4"},
            {"发布时间": "2026-12-28 06:00 ET", "媒体": "WSJ", "新闻标题": "Amazon AWS announces new region", "原文": "https://example.org/5"},
        ]
    )
    monkeypatch.setattr("src.providers.market.Market.news", lambda self: (fake_news_df, meta))
    s_res = analyze(cache, cfg, {"module": "sentiment", "symbol": "MSFT"})
    assert s_res["data"]["directCount"] == 1
    assert s_res["data"]["rows"][0]["direct"] is True and s_res["data"]["rows"][1]["direct"] is False
    assert any("1/5" in w for w in s_res["warnings"])

    # 4. Preferred stock (BAC-PL) financials returns clear preferred-stock message
    cache_pref = Cache(tmp_path / "pref.sqlite3", httpx.MockTransport(lambda req: httpx.Response(404)))
    with pytest.raises(Unavailable, match="为优先股.*正股 BAC"):
        Market(cfg, cache_pref, "BAC-PL").financials()

    # 5. DWAC redirected to DJT triggers explicit identity_changed warning
    djt_html = """<html><head><link rel="canonical" href="https://stockanalysis.com/stocks/djt/history/"></head>
    <table><tr><th>Date</th><th>Open</th><th>High</th><th>Low</th><th>Close</th><th>Adj. Close</th><th>Change</th><th>Volume</th></tr>
    <tr><td>Dec 28, 2026</td><td>1.80</td><td>1.90</td><td>1.75</td><td>1.88</td><td>1.88</td><td>+2.0%</td><td>25,200,000</td></tr></table></html>"""

    def dwac_handler(req):
        u = str(req.url)
        if "query1.finance.yahoo.com" in u:
            return httpx.Response(429)
        if "/stocks/dwac/history/" in u:
            return httpx.Response(301, headers={"Location": "/stocks/djt/history/"})
        return httpx.Response(200, text=djt_html)

    cache_dwac = Cache(tmp_path / "dwac.sqlite3", httpx.MockTransport(dwac_handler))
    df_dwac, _ = Market(cfg, cache_dwac, "DWAC").prices()
    assert df_dwac.attrs.get("identity_changed") is True and df_dwac.attrs.get("resolved_symbol") == "DJT"
    assert "身份变更" in df_dwac.attrs["warning"]

    # 6. Fake FRED_API_KEY surfaces explicit invalid-key message (HTTP 400 from FRED API)
    save_credentials({"FRED_API_KEY": "bad_fake_key_12345"}, root=tmp_path)
    cfg_fred = load(tmp_path)
    cache_fred = Cache(tmp_path / "fk.sqlite3", httpx.MockTransport(lambda req: httpx.Response(400, json={"error_code": 400})))
    with pytest.raises(Unavailable, match="FRED_API_KEY 无效或格式错误"):
        analyze(cache_fred, cfg_fred, {"module": "macro", "symbol": "NVDA"})

    # 7. Parquet split guard discards inconsistent pre-split cached adjclose instead of splicing a jump
    pdir = tmp_path / "data/parquet"
    pdir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "日期": ["2026-12-24", "2026-12-23"],
            "收盘": [1000.0, 990.0],
            "复权收盘": [1000.0, 990.0],  # pre-10:1-split old values
            "成交量": [100, 100],
            "开盘": [1000.0, 990.0],
            "最高": [1010.0, 995.0],
            "最低": [995.0, 985.0],
        }
    ).to_parquet(pdir / "SPLIT.parquet", index=False)
    split_html = """<html><table>
    <tr><th>Date</th><th>Open</th><th>High</th><th>Low</th><th>Close</th><th>Adj. Close</th><th>Change</th><th>Volume</th></tr>
    <tr><td>Dec 28, 2026</td><td>101.0</td><td>102.0</td><td>100.0</td><td>101.5</td><td>101.5</td><td>+1.5%</td><td>1,000</td></tr>
    <tr><td>Dec 24, 2026</td><td>100.0</td><td>101.0</td><td>99.5</td><td>100.0</td><td>100.0</td><td>+0.5%</td><td>1,000</td></tr>
    </table></html>"""

    def split_handler(req):
        if "query1.finance.yahoo.com" in str(req.url):
            return httpx.Response(429)
        return httpx.Response(200, text=split_html)

    cache_sp = Cache(tmp_path / "sp.sqlite3", httpx.MockTransport(split_handler))
    df_sp, _ = Market(cfg, cache_sp, "SPLIT").prices()
    # Pre-split 2026-12-23 (990.0) must be discarded rather than spliced with post-split 100.0
    assert len(df_sp) == 2 and "2026-12-23" not in set(df_sp["日期"])


def test_round5_adr_filings_fmp_402_ai_401_usage_sec_chinese_and_form4_cache(tmp_path):
    from datetime import date
    from src.analysis import llm_summary
    from src.config import save_credentials
    from src.providers.edgar import Edgar

    # 1. SEC_USER_AGENT Chinese name gets specific helpful error
    with pytest.raises(ValueError, match="仅支持英文姓名与邮箱"):
        save_credentials({"SEC_USER_AGENT": "张三 test@example.com"}, root=tmp_path)

    save_credentials(
        {
            "SEC_USER_AGENT": "ZhangSan test@example.com",
            "FMP_API_KEY": "dummy_fmp_key",
            "OLLAMA_API_KEY": "dummy_ai_key",
            "OLLAMA_BASE_URL": "https://ollama.com/v1",
            "OLLAMA_MODEL": "glm-5.3-flash",
        },
        root=tmp_path,
    )
    cfg = load(tmp_path)
    with database(cfg.db):
        pass

    # 2. FMP 402 free-plan restriction gives clear plan message
    c_fmp = Cache(tmp_path / "fmp402.sqlite3", httpx.MockTransport(lambda req: httpx.Response(402, text="Premium Query Parameter")))
    with pytest.raises(Unavailable, match="免费套餐"):
        Market(cfg, c_fmp, "GOOG").fmp()

    # 3. AI 401 gives actionable mismatch diagnostic; 200 captures usage tokens
    r401 = llm_summary.summarize("# 报告\nNVDA", cfg, transport=httpx.MockTransport(lambda req: httpx.Response(401)))
    assert r401.status == "degraded" and "同属同一家服务商" in r401.reason and "ollama.com" in r401.reason

    r200 = llm_summary.summarize(
        "# 报告\nNVDA",
        cfg,
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "核心观察：稳健"}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
                },
            )
        ),
    )
    assert r200.status == "ok" and r200.usage["total_tokens"] == 150
    assert "150 tokens" in llm_summary.format_ai_section(r200)

    # 4. ADR 20-F / 6-K filings supported & Form 4 force-refresh skips re-downloading immutable XMLs
    xml_fetches = {"n": 0}
    index_fetches = {"n": 0}

    def sec_handler(req):
        u = str(req.url)
        if "company_tickers.json" in u:
            return httpx.Response(200, json={"0": {"cik_str": 1329099, "ticker": "BIDU", "title": "Baidu"}})
        if "CIK0001329099.json" in u:
            index_fetches["n"] += 1
            return httpx.Response(
                200,
                json={
                    "filings": {
                        "recent": {
                            "form": ["20-F", "6-K", "4"],
                            "primaryDocument": ["bidu-20f.htm", "bidu-6k.htm", "f4.xml"],
                            "accessionNumber": ["0001-01", "0001-02", "0001-03"],
                            "reportDate": ["2025-12-31", "2026-11-15", "2026-12-20"],
                            "filingDate": ["2026-03-15", "2026-11-18", "2026-12-22"],
                        }
                    }
                },
            )
        if u.endswith("f4.xml"):
            xml_fetches["n"] += 1
            return httpx.Response(
                200,
                text='<ownershipDocument><reportingOwner><reportingOwnerId><rptOwnerCik>1</rptOwnerCik><rptOwnerName>Exec</rptOwnerName></reportingOwnerId></reportingOwner><nonDerivativeTransaction><transactionDate><value>2026-12-20</value></transactionDate><transactionCoding><transactionCode>S</transactionCode></transactionCoding><transactionAmounts><transactionShares><value>10</value></transactionShares></transactionAmounts></nonDerivativeTransaction></ownershipDocument>',
            )
        return httpx.Response(404)

    c_sec = Cache(tmp_path / "sec5.sqlite3", httpx.MockTransport(sec_handler))
    ed = Edgar(cfg, c_sec, "BIDU")
    df_fil, _ = ed.filings()
    assert df_fil["表单"].tolist() == ["20-F", "6-K"]

    ed.form4(days=90, as_of=date(2026, 12, 29))
    assert xml_fetches["n"] == 1
    # Force-refresh re-fetches submissions index, but reuses immutable cached XML!
    with c_sec.force_refresh(True):
        ed.form4(days=90, as_of=date(2026, 12, 29))
    assert index_fetches["n"] >= 2 and xml_fetches["n"] == 1


def test_round6_halted_all_down_direct_sentiment_and_valuation_period(tmp_path, monkeypatch):
    """Round 6: halted stock quarantined from mover/portfolio; all-down wording; direct sentiment; valuation period."""
    from src.analysis import report
    from src.storage.watchlist import save_watchlist

    cfg = load(tmp_path)
    save_watchlist(["NVDA", "MSFT", "SIVB"], tmp_path)
    cache = Cache(tmp_path / "r6.sqlite3")
    meta = SourceMeta(
        source="Yahoo Finance",
        fetched_at=datetime(2026, 12, 29, 2, 0, tzinfo=UTC),
        endpoint="https://example.org/r6",
        license_note="测试样例",
        stale=False,
    )
    active_dates = pd.bdate_range("2026-11-16", "2026-12-28").strftime("%Y-%m-%d").tolist()
    halted_dates = pd.bdate_range("2023-02-01", "2023-03-09").strftime("%Y-%m-%d").tolist()

    def fake_prices(self):
        if self.symbol == "SIVB":
            vals = [260.0] * (len(halted_dates) - 1) + [106.04]
            df = pd.DataFrame({"日期": halted_dates, "收盘": vals, "复权收盘": vals})
            df.attrs["delisted_or_halted"] = True
            return df, meta
        # Both active stocks closed DOWN on the latest day -> must NOT say "领涨"
        vals = [100.0 + i * 0.5 for i in range(len(active_dates) - 1)]
        vals.append(vals[-1] * (0.9978 if self.symbol == "NVDA" else 0.985))
        return pd.DataFrame({"日期": active_dates, "收盘": vals, "复权收盘": vals}), meta

    def fake_stats(m):
        return {
            "symbol": m.symbol,
            "basis": "TTM",
            "as_of": "2026-12-28",
            "pe": 28.0,
            "forward": 24.0,
            "ps": 10.0,
            "roe": 30.0,
            "margin": 32.0,
            "change": 10.0,
            "fcf": 4.0,
            "eps": 5.0,
        }, meta

    def fake_news(self):
        if self.symbol == "MSFT":
            # 3 broad-market headlines + 1 direct MSFT headline -> direct must be prioritized first!
            rows = [
                {"新闻标题": "Tech stocks rally as chip demand climbs", "原文": "https://example.org/b1", "发布时间": "2026-12-28 14:00"},
                {"新闻标题": "Wall Street futures edge higher today", "原文": "https://example.org/b2", "发布时间": "2026-12-28 13:00"},
                {"新闻标题": "Nvidia expands datacenter roadmap", "原文": "https://example.org/b3", "发布时间": "2026-12-28 12:00"},
                {"新闻标题": "Microsoft Azure AI bookings beat expectations", "原文": "https://example.org/d1", "发布时间": "2026-12-28 11:00"},
            ]
        else:
            rows = [
                {"新闻标题": "Market opens flat ahead of Fed minutes", "原文": "https://example.org/m1", "发布时间": "2026-12-28 10:00"},
                {"新闻标题": "Bond yields rise slightly across curve", "原文": "https://example.org/m2", "发布时间": "2026-12-28 09:00"},
                {"新闻标题": "Tech sector watches tariff headlines", "原文": "https://example.org/m3", "发布时间": "2026-12-28 08:00"},
            ]
        return pd.DataFrame(rows), meta

    monkeypatch.setattr("src.providers.market.Market.prices", fake_prices)
    monkeypatch.setattr("src.analysis.peers.statistics", fake_stats)
    monkeypatch.setattr("src.providers.market.Market.news", fake_news)
    monkeypatch.setattr("src.analysis.sentiment.classify", lambda titles: [("正面", 0.95) for _ in titles])
    monkeypatch.setattr(
        "src.providers.market.Market.insiders",
        lambda self, **kw: (pd.DataFrame(columns=["日期", "姓名", "交易", "股数", "每股美元", "身份"]), meta),
    )
    monkeypatch.setattr("src.providers.market.Market.holders", lambda self: (_ for _ in ()).throw(Unavailable("no 13f")))
    monkeypatch.setattr("src.analysis.macro.series_data", lambda m, k: (_ for _ in ()).throw(Unavailable("no macro")))

    # Simulated morning catch-up on Tue Dec 29 01:00 UTC (Mon Dec 28 20:00 ET, after close)
    res = report.generate_watchlist_report(
        cache, cfg, include_ai=False, now=datetime(2026, 12, 29, 1, 0, tzinfo=UTC)
    )
    # Filename anchored to content trade date 2026-12-28, NOT UTC generation day 2026-12-29!
    assert res.path.name == "2026-12-28_watchlist.md"
    assert res.date == "2026-12-28"
    # Halted SIVB quarantined out of mover radar & marked 已停更 in SourceMeta
    assert "停更/退市警示（SIVB）" in res.markdown
    assert "| SIVB 日线 | Yahoo Finance |" in res.markdown and "| 已停更 |" in res.markdown
    # All-down wording: no "领涨" when best return is negative
    assert "全线承压（无上涨标的），相对抗跌 `NVDA`" in res.markdown
    assert "领涨 `NVDA`" not in res.markdown
    # Direct headline prioritized first for MSFT and 0-direct NVDA must NOT trigger stock sentiment alert
    assert "舆情倾向明显（NVDA）" not in res.markdown
    msft_sec = res.markdown.split("### MSFT")[1].split("### SIVB")[0]
    first_bullet = [ln for ln in msft_sec.splitlines() if ln.startswith("- `")][0]
    assert "`直接相关`" in first_bullet and "Microsoft Azure AI" in first_bullet
    # Valuation data period annotated
    assert "TTM·2026-12-28" in res.markdown and "估值与盈利（TTM · 截至 2026-12-28）" in res.markdown

    # Same trade day + SAME stock basket updates in place (no duplicate pile-up)
    res2 = report.generate_watchlist_report(
        cache, cfg, include_ai=False, now=datetime(2026, 12, 29, 2, 0, tzinfo=UTC)
    )
    assert res2.path.name == "2026-12-28_watchlist.md"
    assert [x["name"] for x in report.list_reports(tmp_path)] == ["2026-12-28_watchlist.md"]

    # Same trade day + DIFFERENT stock basket keeps BOTH reports separately!
    res3 = report.generate_watchlist_report(
        cache, cfg, symbols=["NVDA", "MSFT"], include_ai=False, now=datetime(2026, 12, 29, 3, 0, tzinfo=UTC)
    )
    assert res3.path.name == "2026-12-28_NVDA-MSFT_watchlist.md"
    listed_names = [x["name"] for x in report.list_reports(tmp_path)]
    assert set(listed_names) == {"2026-12-28_watchlist.md", "2026-12-28_NVDA-MSFT_watchlist.md"}
    assert "NVDA" in report.read_report("2026-12-28_NVDA-MSFT_watchlist.md", tmp_path)

    # Deleting either report works and rejects traversal
    with pytest.raises(ValueError):
        report.delete_report("../.env", tmp_path)
    assert report.delete_report("2026-12-28_NVDA-MSFT_watchlist.md", tmp_path) == "2026-12-28_NVDA-MSFT_watchlist.md"
    assert [x["name"] for x in report.list_reports(tmp_path)] == ["2026-12-28_watchlist.md"]


def test_round6_intraday_bar_excluded_and_job_status_and_truncation_and_retention(tmp_path, monkeypatch):
    """Round 6: intraday unclosed bar dropped, job_daily_report partial/error on symbol/AI failures, AI truncation disclosed, old reports pruned."""
    from datetime import date

    from src.analysis import llm_summary, report
    from src.config import save_credentials
    from src.scheduler import job_daily_report
    from src.storage.watchlist import save_watchlist

    cfg = load(tmp_path)
    save_watchlist(["NVDA", "BADX"], tmp_path)
    save_credentials({"OLLAMA_API_KEY": "dummy_key"}, root=tmp_path)
    cfg = load(tmp_path)
    cache = Cache(tmp_path / "r6b.sqlite3")
    meta = SourceMeta(
        source="Yahoo Finance",
        fetched_at=datetime(2026, 12, 29, 16, 0, tzinfo=UTC),
        endpoint="https://example.org/r6b",
        license_note="测试样例",
        stale=False,
    )
    # Include Tue 2026-12-29 intraday unclosed bar at 999.0!
    dates = pd.bdate_range("2026-12-01", "2026-12-29").strftime("%Y-%m-%d").tolist()

    def fake_prices(self):
        if self.symbol == "BADX":
            raise Unavailable("无法获取行情")
        vals = [100.0 + i for i in range(len(dates) - 1)] + [999.0]
        return pd.DataFrame({"日期": dates, "收盘": vals, "复权收盘": vals}), meta

    monkeypatch.setattr("src.providers.market.Market.prices", fake_prices)
    monkeypatch.setattr(
        "src.analysis.peers.statistics",
        lambda m: ({"symbol": m.symbol, "basis": "TTM", "as_of": "2026-12-28", "pe": 25.0, "forward": 20.0, "ps": 8.0, "roe": 20.0, "margin": 20.0, "change": 5.0, "fcf": 3.0, "eps": 4.0}, meta),
    )
    monkeypatch.setattr(
        "src.providers.market.Market.news",
        lambda self: (pd.DataFrame({"新闻标题": ["NVIDIA reports record growth"], "原文": ["https://example.org/n"]}), meta),
    )
    monkeypatch.setattr("src.analysis.sentiment.classify", lambda titles: [("正面", 0.9) for _ in titles])
    monkeypatch.setattr(
        "src.providers.market.Market.insiders",
        lambda self, **kw: (pd.DataFrame(columns=["日期", "姓名", "交易", "股数", "每股美元", "身份"]), meta),
    )
    monkeypatch.setattr("src.providers.market.Market.holders", lambda self: (_ for _ in ()).throw(Unavailable("no 13f")))
    monkeypatch.setattr("src.analysis.macro.series_data", lambda m, k: (_ for _ in ()).throw(Unavailable("no macro")))

    # Tue Dec 29 at 11:00 ET (16:00 UTC) -> mid-session! Unclosed 2026-12-29 bar (999.0) MUST be excluded!
    res = report.generate_watchlist_report(
        cache,
        cfg,
        include_ai=True,
        ai_transport=httpx.MockTransport(lambda req: httpx.Response(503)),
        now=datetime(2026, 12, 29, 16, 0, tzinfo=UTC),
    )
    assert res.date == "2026-12-28"
    assert "$999.00" not in res.markdown
    assert any("未收盘 bar" in w for w in res.warnings)
    assert "BADX" in res.failed_symbols
    assert any("BADX 行情缺失" in w for w in res.warnings)
    assert any("AI 摘要降级" in w for w in res.warnings)

    # AI context truncation disclosure (before monkeypatching summarize)
    long_doc = (
        "# 美股自选股投研晨报\n\n### NVDA · 最新\n"
        + ("A" * 1800)
        + "\n### MSFT · 最新\n"
        + ("B" * 1800)
        + "\n## 六、数据来源与时效标注（SourceMeta）\n| a | b |\n"
    )
    tr = llm_summary.summarize(
        long_doc,
        cfg,
        limit=2600,
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"choices": [{"message": {"content": "核心观察：仅覆盖未截断部分"}}]})
        ),
    )
    assert tr.truncated is True and "MSFT" in tr.omitted_sections
    sec_md = llm_summary.format_ai_section(tr)
    assert "上下文截断提示" in sec_md and "MSFT" in sec_md

    # job_daily_report must report partial (not ok!) when a symbol or AI fails
    monkeypatch.setattr(
        "src.analysis.llm_summary.summarize",
        lambda md, c, **kw: llm_summary.SummaryResult(text=None, model=c.model, status="degraded", reason="HTTP 503"),
    )
    entry = job_daily_report(cfg, cache, include_ai=True)
    assert entry["status"] == "partial"

    # job_daily_report must report error when ALL symbols fail prices
    save_watchlist(["BADX"], tmp_path)
    entry_err = job_daily_report(cfg, cache, include_ai=False)
    assert entry_err["status"] == "error"

    # Old report retention pruning (keeps >= keep_min newest, deletes files older than keep_days)
    rep_dir = tmp_path / "reports"
    rep_dir.mkdir(exist_ok=True)
    for d in ("2026-01-01", "2026-02-01", "2026-12-20", "2026-12-27"):
        (rep_dir / f"{d}_watchlist.md").write_text("# old", encoding="utf8")
    removed = report.prune_old_reports(tmp_path, keep_days=90, keep_min=2, as_of=date(2026, 12, 29))
    assert "2026-01-01_watchlist.md" in removed and "2026-02-01_watchlist.md" in removed
    assert (rep_dir / "2026-12-27_watchlist.md").is_file()


def test_round6b_corruption_self_healing_and_strict_param_types(tmp_path):
    """Round 6b: FinBERT corrupt quarantine, SEC cache self-heal, .env numeric fallback, strict 400 param types, watchlist/status quarantine."""
    import time
    from datetime import date

    from src.analysis.sentiment import ensure_model, model_status
    from src.config import save_credentials
    from src.providers.edgar import Edgar
    from src.scheduler import automation_snapshot, status_path
    from src.storage.watchlist import load_watchlist_with_status, save_watchlist, watchlist_path

    # 1. FinBERT corrupt/empty files must NOT claim ready; ensure_model quarantines and re-downloads; truncated download rejected
    mdir = tmp_path / "finbert_corrupt"
    mdir.mkdir()
    (mdir / "config.json").write_bytes(b"")
    (mdir / "tokenizer.json").write_bytes(b"not-json-garbage")
    (mdir / "model.onnx").write_bytes(b"<html>404</html>")
    st_bad = model_status(mdir)
    assert st_bad["state"] == "error" and "损坏" in st_bad["error"]

    stub_cfg = json.dumps({"model_type": "bert", "pad": "a" * 100}).encode()
    stub_tok = json.dumps({"version": "1.0", "model": {"pad": "b" * 100}}).encode()
    stub_onnx = b"\x08\x07\x12\x07pytorch" + b"\x02" * 200
    small_limits = {"config.json": 20, "tokenizer.json": 20, "model.onnx": 50}

    # Truncated Content-Length must fail & NOT save partial file
    with pytest.raises(Unavailable, match="下载截断"):
        ensure_model(
            mdir,
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, content=b"short", headers={"Content-Length": "9999"})
            ),
            min_sizes=small_limits,
        )
    # Existing corrupt files were quarantined to .corrupt.* backups
    assert any(".corrupt." in p.name for p in mdir.iterdir())

    def good_model_handler(req):
        u = str(req.url)
        if u.endswith("config.json"):
            return httpx.Response(200, content=stub_cfg)
        if u.endswith("tokenizer.json"):
            return httpx.Response(200, content=stub_tok)
        return httpx.Response(200, content=stub_onnx)

    ensure_model(mdir, transport=httpx.MockTransport(good_model_handler), min_sizes=small_limits)
    assert (mdir / "model.onnx").read_bytes() == stub_onnx

    # 2. SEC cache corruption self-heals on submissions JSON & Form 4 XML
    save_credentials({"SEC_USER_AGENT": "Test User test@example.org"}, root=tmp_path)
    cfg = load(tmp_path)
    with database(cfg.db):
        pass
    sub_url = "https://data.sec.gov/submissions/CIK0001045810.json"
    xml_url = "https://www.sec.gov/Archives/edgar/data/1045810/000101/f4.xml"
    fetches = {"sub": 0, "xml": 0}

    def sec_heal_handler(req):
        u = str(req.url)
        if u == sub_url:
            fetches["sub"] += 1
            return httpx.Response(
                200,
                json={
                    "filings": {
                        "recent": {
                            "form": ["4"],
                            "primaryDocument": ["f4.xml"],
                            "accessionNumber": ["0001-01"],
                            "reportDate": ["2026-12-20"],
                            "filingDate": ["2026-12-22"],
                        }
                    }
                },
            )
        if u == xml_url:
            fetches["xml"] += 1
            return httpx.Response(
                200,
                text='<ownershipDocument><reportingOwner><reportingOwnerId><rptOwnerCik>1</rptOwnerCik><rptOwnerName>CEO</rptOwnerName></reportingOwnerId></reportingOwner><nonDerivativeTransaction><transactionDate><value>2026-12-20</value></transactionDate><transactionCoding><transactionCode>S</transactionCode></transactionCoding><transactionAmounts><transactionShares><value>100</value></transactionShares></transactionAmounts></nonDerivativeTransaction></ownershipDocument>',
            )
        return httpx.Response(404)

    cache = Cache(tmp_path / "sec_heal.sqlite3", httpx.MockTransport(sec_heal_handler))
    # Inject garbage bytes into cache for BOTH submissions JSON and 7-day Form 4 XML
    with sqlite3.connect(cache.path) as db:
        db.execute("INSERT INTO responses VALUES (?,?,?)", (sub_url, time.time(), b"{broken-json"))
        db.execute("INSERT INTO responses VALUES (?,?,?)", (xml_url, time.time(), b"<not-valid-xml"))
    df_f4, _ = Edgar(cfg, cache, "NVDA").form4(days=90, as_of=date(2026, 12, 29))
    assert fetches["sub"] == 1 and fetches["xml"] == 1 and len(df_f4) == 1

    # 3. Corrupted .env numeric values never crash load() or save_credentials()
    (tmp_path / ".env").write_text("SEC_RPS=abc\nFMP_DAILY_LIMIT=1.5\n", encoding="utf8")
    cfg_bad = load(tmp_path)
    assert cfg_bad.sec_rps == 5 and cfg_bad.fmp_daily_limit == 250 and len(cfg_bad.warnings) == 2
    save_credentials({"SEC_USER_AGENT": "Recover User rec@example.org"}, root=tmp_path)
    assert load(tmp_path).credentials["SEC_USER_AGENT"] == "Recover User rec@example.org"

    # 4. Bad parameter types & booleans rejected with Unavailable (-> HTTP 400), never 500 or silent bool->1
    for bad_params in (
        {"module": "portfolio", "symbols": ["NVDA", "AAPL"]},
        {"module": "portfolio", "symbols": 12345},
        {"module": "portfolio", "symbols": "NVDA,AAPL", "method": ["risk"]},
        {"module": "valuation", "symbol": "NVDA", "growth": [8]},
        {"module": "valuation", "symbol": "NVDA", "growth": True},
        {"module": "valuation", "symbol": "NVDA", "discount": float("nan")},
        {"module": "backtest", "symbol": "NVDA", "fee_bps": True},
        {"module": "backtest", "symbol": "NVDA", "fee_bps": -5},
        {"module": "backtest", "symbol": "NVDA", "window": ["5/15"]},
    ):
        with pytest.raises(Unavailable):
            analyze(cache, cfg_bad, bad_params)
    with pytest.raises(Unavailable):
        p1.query(cache, cfg_bad, "NVDA", ["prices"])

    # 5. Corrupted watchlist.json & automation_status.json are quarantined (not silently wiped) and emit warnings
    wl_file = watchlist_path(tmp_path)
    wl_file.parent.mkdir(parents=True, exist_ok=True)
    wl_file.write_text("{corrupt-watchlist", encoding="utf8")
    syms, wl_warn = load_watchlist_with_status(tmp_path)
    assert syms == ["NVDA", "AAPL", "MSFT"]
    assert wl_warn and "watchlist.json 损坏" in wl_warn
    assert any(p.name.startswith("watchlist.json.corrupt.") for p in wl_file.parent.iterdir())
    # Saving new watchlist preserves the quarantined backup
    save_watchlist(["NVDA", "TSM"], tmp_path)
    assert any(p.name.startswith("watchlist.json.corrupt.") for p in wl_file.parent.iterdir())

    st_file = status_path(tmp_path)
    st_file.write_text("{corrupt-status", encoding="utf8")
    snap = automation_snapshot(tmp_path)
    assert snap.get("warning") and "automation_status.json 损坏" in snap["warning"]
    assert any(p.name.startswith("automation_status.json.corrupt.") for p in st_file.parent.iterdir())


def test_job_run_all_and_scheduler_next_run_snapshot(tmp_path, monkeypatch):
    """One-click run_all updates all 5 jobs' statuses and automation_snapshot exposes live next_run."""
    from src.scheduler import (
        JOB_FUNCS,
        automation_snapshot,
        build_scheduler,
        job_run_all,
        _record_run,
    )

    cfg = load(tmp_path)
    cache = Cache(tmp_path / "run_all.sqlite3")
    for jid in ("market_update", "form4_update", "sec13f_update", "earnings_calendar"):
        monkeypatch.setitem(
            JOB_FUNCS,
            jid,
            lambda cfg=None, cache=None, _id=jid: _record_run(cfg.root, _id, "ok", f"{_id} done"),
        )
    monkeypatch.setattr(
        "src.scheduler.job_daily_report",
        lambda cfg=None, cache=None, include_ai=True: _record_run(
            cfg.root,
            "daily_report",
            "ok",
            "report done",
            extra={"report": "2026-12-28_watchlist.md", "ai_status": "skipped"},
        ),
    )

    res = job_run_all(cfg, cache, include_ai=False)
    assert res["status"] == "ok" and res["report"] == "2026-12-28_watchlist.md"
    assert set(res["steps"].keys()) == set(JOB_FUNCS.keys())

    sched = build_scheduler(cfg, background=True)
    sched.start()
    try:
        snap = automation_snapshot(tmp_path, scheduler=sched)
        assert snap["scheduler_active"] is True
        assert all(j["last_run"] is not None for j in snap["jobs"])
        assert all(j["next_run"] is not None for j in snap["jobs"])
    finally:
        sched.shutdown(wait=False)



