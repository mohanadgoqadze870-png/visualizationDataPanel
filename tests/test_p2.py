import os
from pathlib import Path
import numpy as np
import pandas as pd
import pytest
from src.analysis import backtest, macro, peers, portfolio, sentiment, valuation
from src.storage.cache import Unavailable

os.environ.setdefault(
    "MPLCONFIGDIR", str(Path(__file__).resolve().parents[1] / "data/mpl")
)


def test_dcf_perpetuity():
    flat = valuation.dcf(5, 0, 10, 0)
    assert flat["value"] == pytest.approx(50)
    assert valuation.dcf(5, 0, 12, 0)["value"] < 50
    with pytest.raises(Unavailable):
        valuation.dcf(5, 4, 5, 5)
    with pytest.raises(Unavailable):
        valuation.dcf(-1, 4, 8, 3)


def test_comparables():
    assert peers.number("$4.20") == 4.2
    assert peers.number("n/a") is None
    values = peers.benchmark([{"pe": 5}, {"pe": None}, {"pe": 8}])
    assert values["pe"] == 6.5 and values["roe"] is None


def test_cpi():
    raw = pd.Series(
        [100, 200, 105, 206],
        index=pd.to_datetime(["2024-01-01", "2024-02-01", "2025-01-01", "2025-02-01"]),
    )
    assert macro.transform("CPIAUCSL", raw).tolist() == pytest.approx([5, 3])
    assert macro.transform("GDP", raw).iloc[-1] == pytest.approx(0.206)


def test_finbert():
    out = sentiment.classify(
        [
            "Net profit surged by 50% in the quarter.",
            "Net losses widened sharply as sales plunged.",
        ]
    )
    assert [i[0] for i in out] == ["正面", "负面"]
    assert all(0 <= s <= 1 for _, s in out)


def test_backtest_execution_and_drawdowns():
    price = pd.Series(
        [
            50,
            51,
            53,
            52,
            48,
            41,
            44,
            46,
            49,
            50,
            48,
            52,
            49,
            46,
            41,
            40,
            44,
            48,
            49,
            42,
            43,
            45,
            49,
            50,
            55,
        ],
        index=pd.bdate_range("2025-01-01", periods=25),
    )
    signal = backtest.targets(price, 2, 4)
    assert signal.iloc[3] == 0 and signal.iloc[4] == 1
    nav = (
        1 + price.pct_change().iloc[4:] * signal.iloc[4:].shift(1, fill_value=0)
    ).cumprod() * 100
    result = backtest.simulate(price, 2, 4)
    assert result["strategy"] == pytest.approx(nav.tolist(), abs=0.0001)
    assert result["mdd"] == pytest.approx(((nav / nav.cummax() - 1) * 100).min())
    assert result["trades"] > 0
    assert len(result["events"]) == result["trades"]
    assert 0 <= result["exposure"] <= 100
    assert result["holdMdd"] <= 0
    with_fee = backtest.simulate(price, 2, 4, fee_bps=10.0)
    assert with_fee["total"] < result["total"]
    assert with_fee["feeBps"] == 10.0


@pytest.mark.parametrize("method", ["risk", "equal", "hrp"])
def test_portfolio(method):
    prices = pd.DataFrame(
        (1 + np.random.default_rng(12).normal(0, 0.01, (55, 3))).cumprod(axis=0),
        index=pd.bdate_range("2025-01-01", periods=55),
        columns=list("ABC"),
    )
    result = portfolio.risk(prices, method)
    assert sum(result["weights"]) == pytest.approx(100)
    assert min(result["weights"]) >= 0 and result["corr"][0][0] == 1
    assert sum(result["contribution"]) == pytest.approx(100)
    assert result["diversificationRatio"] >= 1.0
    assert result["weightedVol"] >= result["vol"] - 1e-6
    assert result["equalVol"] > 0
    if method == "risk":
        assert np.ptp(result["contribution"]) < 0.3


def test_hrp_pair():
    sample = pd.DataFrame(
        np.random.default_rng(95).uniform(96, 104, (36, 2)),
        columns=["NVDA", "AAPL"],
        index=pd.bdate_range("2025-03-03", periods=36),
    )
    weights = portfolio.risk(sample, "hrp")["weights"]
    assert sum(weights) == pytest.approx(100) and min(weights) > 0
