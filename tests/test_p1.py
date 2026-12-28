import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from p1 import query
from src.config import load, save_credentials
from src.storage.cache import Cache, Unavailable
from src.storage.db import database


def setup(tmp_path, handler):
    cfg = load(tmp_path)
    with database(cfg.db):
        pass
    return cfg, Cache(
        tmp_path / "responses.sqlite", httpx.MockTransport(handler) if handler else None
    )


def test_settings(tmp_path):
    save_credentials(
        {"FMP_API_KEY": "dummy001", "SEC_USER_AGENT": "Test App test@example.org"},
        root=tmp_path,
    )
    save_credentials({"FMP_API_KEY": "", "FRED_API_KEY": "dummy002"}, root=tmp_path)
    assert load(tmp_path).credentials["FMP_API_KEY"] == "dummy001"
    assert (tmp_path / ".env").stat().st_mode & 0o777 == 0o600
    save_credentials({}, ["FRED_API_KEY"], root=tmp_path)
    assert not load(tmp_path).credentials["FRED_API_KEY"]


@pytest.mark.parametrize(
    "key,val",
    [
        ("FMP_API_KEY", "key\nOTHER=5"),
        ("SEC_USER_AGENT", "missing"),
        ("UNKNOWN", "key"),
    ],
)
def test_bad_credentials(tmp_path, key, val):
    with pytest.raises(ValueError):
        save_credentials({key: val}, root=tmp_path)
    assert not (tmp_path / ".env").exists()


def test_missing(tmp_path):
    cfg, c = setup(tmp_path, lambda r: pytest.fail("request without credentials"))
    for k in ("fmp", "UNRATE", "filings", "form4", "berkshire"):
        with pytest.raises(Unavailable, match="请先填写"):
            query(c, cfg, "AAPL", k)


def test_fmp_cache_limit(tmp_path):
    (tmp_path / ".env").write_text("FMP_DAILY_LIMIT=1\n")
    save_credentials({"FMP_API_KEY": "dummy_key"}, root=tmp_path)

    def handler(req):
        assert req.url.params["apikey"] == "dummy_key"
        return httpx.Response(
            200, json=[{"date": "2025-12-31", "reportedCurrency": "USD", "revenue": 10}]
        )

    cfg, c = setup(tmp_path, handler)
    data = query(c, cfg, "NVDA", "fmp")
    assert "dummy_key" not in json.dumps(data)
    assert data["rows"][0]["净利润"] is None
    assert query(c, cfg, "NVDA", "fmp")["state"] == "缓存"
    with pytest.raises(Unavailable, match="上限"):
        query(c, cfg, "AAPL", "fmp")
    with database(cfg.db) as db:
        assert db.execute("SELECT COUNT(*) FROM financial_snapshots").fetchone() == (3,)


def test_fred_missing_and_expiry(tmp_path):
    save_credentials({"FRED_API_KEY": "dummy_key"}, root=tmp_path)

    def handler(req):
        return httpx.Response(
            200, json={"observations": [{"date": "2025-12-01", "value": "."}]}
        )

    cfg, c = setup(tmp_path, handler)
    data = query(c, cfg, "AAPL", "GDP")
    assert "dummy_key" not in json.dumps(data)
    assert None in data["rows"][0].values()
    with sqlite3.connect(c.path) as db:
        db.execute("UPDATE responses SET at=1")
    c.client = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(429))
    )
    c.next.clear()
    old = query(c, cfg, "AAPL", "GDP")
    assert old["stale"] and "429" in old["warning"] and old["at"].startswith("1970")


def test_sec_xml(tmp_path):
    save_credentials({"SEC_USER_AGENT": "Test App test@example.org"}, root=tmp_path)
    tx_day = (datetime.now(UTC).date() - timedelta(days=5)).isoformat()
    file_day = (datetime.now(UTC).date() - timedelta(days=3)).isoformat()

    def handler(req):
        assert req.headers["User-Agent"] == "Test App test@example.org"
        if req.url.host == "data.sec.gov":
            return httpx.Response(
                200,
                json={
                    "filings": {
                        "recent": {
                            "form": ["4", "13F-HR"],
                            "primaryDocument": [
                                "xslF345X05/test.xml",
                                "primary_doc.xml",
                            ],
                            "accessionNumber": ["001-001", "002-002"],
                            "reportDate": [tx_day, "2025-03-31"],
                            "filingDate": [file_day, "2025-05-10"],
                        }
                    }
                },
            )
        if req.url.path.endswith("index.json"):
            return httpx.Response(
                200, json={"directory": {"item": [{"name": "table.xml"}]}}
            )
        if req.url.path.endswith("test.xml"):
            return httpx.Response(
                200,
                text=f"""<ownershipDocument><reportingOwnerId><rptOwnerCik>123</rptOwnerCik></reportingOwnerId>
              <nonDerivativeTransaction><transactionDate><value>{tx_day}</value></transactionDate>
              <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
              <transactionAmounts><transactionShares><value>34</value></transactionShares></transactionAmounts>
              </nonDerivativeTransaction></ownershipDocument>""",
            )
        return httpx.Response(
            200,
            text="""<informationTable xmlns="urn:test"><infoTable>
            <cusip>123456789</cusip><nameOfIssuer>Test</nameOfIssuer><value>11</value>
            <shrsOrPrnAmt><sshPrnamt>2</sshPrnamt></shrsOrPrnAmt></infoTable></informationTable>""",
        )

    cfg, c = setup(tmp_path, handler)
    assert query(c, cfg, "AAPL", "form4")["rows"][0]["数量"] == "34"
    assert query(c, cfg, "AAPL", "berkshire")["rows"][0]["CUSIP"] == "123456789"
    with database(cfg.db) as db:
        assert db.execute("SELECT count(*) FROM filings").fetchone() == (2,)
        assert db.execute("SELECT quantity FROM holdings_13f").fetchone() == ("2",)
        assert db.execute("SELECT price_usd FROM form4_transactions").fetchone() == (
            None,
        )


@pytest.mark.smoke
@pytest.mark.skipif(
    os.environ.get("P1_LIVE") != "1", reason="仅在主动运行联网验证时启用"
)
@pytest.mark.parametrize("symbol", ["AAPL", "NVDA"])
def test_public_live(tmp_path, symbol):
    cfg, c = setup(tmp_path, None)
    for field in (
        "prices",
        "financials",
        "forecasts",
        "insiders",
        "holders",
        "news",
        "peers",
    ):
        data = query(c, cfg, symbol, field)
        assert data["rows"] and data["at"] and data["source"] and data["endpoint"]
