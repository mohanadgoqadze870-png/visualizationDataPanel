from datetime import UTC, date, datetime

import httpx
import pandas as pd
import pytest

from src.analysis import llm_summary, report
from src.config import load, save_credentials
from src.providers.base import SourceMeta
from src.providers.edgar import diff_13f
from src.scheduler import JOB_SPECS, automation_snapshot, build_scheduler
from src.storage.cache import Cache, Unavailable
from src.storage.watchlist import (
    DEFAULT_WATCHLIST,
    add_symbol,
    load_watchlist,
    remove_symbol,
    save_watchlist,
)


def test_watchlist_persistence(tmp_path):
    assert load_watchlist(tmp_path) == DEFAULT_WATCHLIST
    saved = save_watchlist(["nvda", "aapl", "NVDA"], tmp_path)
    assert saved == ["NVDA", "AAPL"]
    assert add_symbol("msft", tmp_path) == ["NVDA", "AAPL", "MSFT"]
    assert remove_symbol("AAPL", tmp_path) == ["NVDA", "MSFT"]
    with pytest.raises(ValueError):
        save_watchlist(["BAD TICKER!"], tmp_path)
    with pytest.raises(ValueError):
        save_watchlist([], tmp_path)


def test_diff_13f_actions():
    prev = [
        {"公司": "APPLE INC", "CUSIP": "037833100", "数量": "100", "申报市值（美元）": "20000", "期权": None},
        {"公司": "SOLD CORP", "CUSIP": "111111111", "数量": "50", "申报市值（美元）": "5000", "期权": None},
        {"公司": "FLAT CORP", "CUSIP": "222222222", "数量": "30", "申报市值（美元）": "3000", "期权": None},
        {"公司": "OPT CALL", "CUSIP": "999999999", "数量": "10", "申报市值（美元）": "1000", "期权": "Call"},
    ]
    curr = [
        {"公司": "APPLE INC", "CUSIP": "037833100", "数量": "150", "申报市值（美元）": "33000", "期权": None},
        {"公司": "NEW CO", "CUSIP": "333333333", "数量": "80", "申报市值（美元）": "12000", "期权": None},
        {"公司": "FLAT CORP", "CUSIP": "222222222", "数量": "30", "申报市值（美元）": "3000", "期权": None},
    ]
    rows = {r["CUSIP"]: r for r in diff_13f(curr, prev)}
    assert "999999999" not in rows
    assert rows["037833100"]["变动类型"] == "增持" and rows["037833100"]["变动比例(%)"] == 50.0
    assert rows["111111111"]["变动类型"] == "清仓" and rows["111111111"]["股数变动"] == -50
    assert rows["333333333"]["变动类型"] == "新进" and rows["333333333"]["本期股数"] == 80
    assert rows["222222222"]["变动类型"] == "不变"


def test_llm_summary_modes(tmp_path):
    cfg = load(tmp_path)
    skipped = llm_summary.summarize("# 报告\n内容", cfg)
    assert skipped.status == "skipped" and skipped.text is None

    save_credentials(
        {
            "OLLAMA_API_KEY": "dummy_ollama_key",
            "OLLAMA_BASE_URL": "https://api.example.com/v1",
            "OLLAMA_MODEL": "glm-5.3-flash",
        },
        root=tmp_path,
    )
    cfg = load(tmp_path)
    assert cfg.base_url == "https://api.example.com/v1" and cfg.model == "glm-5.3-flash"
    with pytest.raises(ValueError):
        save_credentials({"OLLAMA_BASE_URL": "ftp://bad"}, root=tmp_path)

    def ok_handler(req):
        assert str(req.url) == "https://api.example.com/v1/chat/completions"
        assert req.headers["Authorization"] == "Bearer dummy_ollama_key"
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "- 核心观察：测试摘要"}}]},
        )

    res = llm_summary.summarize("# 报告\nNVDA 收盘 $140", cfg, transport=httpx.MockTransport(ok_handler))
    assert res.status == "ok" and "测试摘要" in res.text
    section = llm_summary.format_ai_section(res)
    assert "AI 生成，仅供参考" in section and cfg.model in section

    err_res = llm_summary.summarize(
        "# 报告\nNVDA 收盘 $140",
        cfg,
        transport=httpx.MockTransport(lambda req: httpx.Response(503)),
    )
    assert err_res.status == "degraded" and err_res.text is None


def test_daily_report_generation_and_security(tmp_path, monkeypatch):
    cfg = load(tmp_path)
    save_watchlist(["NVDA", "AAPL"], tmp_path)
    cache = Cache(tmp_path / "cache.sqlite3")
    meta = SourceMeta(
        source="Fixture",
        fetched_at=datetime(2026, 12, 28, 9, 0, tzinfo=UTC),
        endpoint="https://example.org/fixture",
        license_note="测试样例",
        stale=False,
    )

    dates = pd.bdate_range("2026-10-01", periods=30).strftime("%Y-%m-%d").tolist()

    def fake_prices(self):
        base = 100.0 if self.symbol == "NVDA" else 200.0
        vals = [base + i * (1.2 if self.symbol == "NVDA" else 0.5) for i in range(30)]
        df = pd.DataFrame({"日期": dates, "收盘": vals, "复权收盘": vals})
        return df, meta

    def fake_stats(market):
        return {
            "symbol": market.symbol,
            "pe": 25.0,
            "forward": 20.0,
            "ps": 10.0,
            "roe": 40.0,
            "margin": 35.0,
            "change": 15.0,
            "fcf": 5.0,
            "eps": 6.0,
        }, meta

    def fake_news(self):
        return pd.DataFrame({"新闻标题": ["Profit surged 40% in quarter."], "原文": ["https://example.org/n1"]}), meta

    def fake_insiders(self):
        return pd.DataFrame(
            [{"日期": "2026-12-20", "姓名": "Jane Doe", "交易": "Sale", "股数": "1,000", "每股美元": "$140", "身份": "CFO"}]
        ), meta

    def fake_holders(self):
        raise Unavailable("测试：13F 暂未配置")

    def fake_macro(market, key):
        return {
            "key": key,
            "title": key,
            "unit": "%" if key != "GDP" else "万亿美元",
            "dates": ["2026-10", "2026-11"],
            "values": [3.5, 3.6],
        }, meta

    monkeypatch.setattr("src.providers.market.Market.prices", fake_prices)
    monkeypatch.setattr("src.analysis.peers.statistics", fake_stats)
    monkeypatch.setattr("src.providers.market.Market.news", fake_news)
    monkeypatch.setattr("src.providers.market.Market.insiders", fake_insiders)
    monkeypatch.setattr("src.providers.market.Market.holders", fake_holders)
    monkeypatch.setattr("src.analysis.macro.series_data", fake_macro)

    res = report.generate_watchlist_report(cache, cfg, report_date=date(2026, 12, 28), include_ai=True)
    assert res.path == tmp_path / "reports" / "2026-12-28_watchlist.md"
    assert res.path.is_file()
    assert res.ai_status == "skipped"
    assert "合规声明" in res.markdown
    assert "今日核心速览与异动雷达" in res.markdown
    assert "数据来源与时效标注（SourceMeta）" in res.markdown
    assert "NVDA" in res.markdown and "AAPL" in res.markdown
    assert "组合收益与风险参考" in res.markdown

    listed = report.list_reports(tmp_path)
    assert len(listed) == 1 and listed[0]["name"] == "2026-12-28_watchlist.md"
    assert "NVDA" in report.read_report("2026-12-28_watchlist.md", tmp_path)
    with pytest.raises(ValueError):
        report.read_report("../.env", tmp_path)


def test_scheduler_jobs_registered(tmp_path):
    cfg = load(tmp_path)
    sched = build_scheduler(cfg, background=True)
    ids = {j.id for j in sched.get_jobs()}
    assert ids == {spec["id"] for spec in JOB_SPECS}
    assert ids == {"market_update", "form4_update", "sec13f_update", "earnings_calendar", "daily_report"}
    snap = automation_snapshot(tmp_path)
    assert len(snap["jobs"]) == 5 and snap["watchlist"] == DEFAULT_WATCHLIST
