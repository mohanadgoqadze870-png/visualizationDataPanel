import threading

import numpy as np
from src.storage.cache import Unavailable

BT_LOCK = threading.Lock()


def targets(prices, fast, slow):
    if not 1 <= fast < slow or len(prices) < slow + 5:
        raise Unavailable("行情不足，或短均线周期必须小于长均线周期")
    signal = prices.rolling(fast).mean() > prices.rolling(slow).mean()
    return signal.shift(1, fill_value=False).astype(float)


def summary(nav):
    returns = nav.pct_change(fill_method=None).dropna()
    vol = returns.std()
    draw = nav / nav.cummax() - 1
    return {
        "total": float(nav.iloc[-1] / nav.iloc[0] - 1) * 100,
        "sharpe": float(returns.mean() / vol * np.sqrt(252)) if vol > 1e-10 else None,
        "mdd": float(draw.min() * 100),
        "draw": (draw * 100).round(4).tolist(),
    }


def simulate(prices, fast, slow, fee_bps=0.0):
    import bt

    if not 0 <= fee_bps <= 100:
        raise Unavailable("单边交易成本需在 0% 至 1% 之间")
    weights = targets(prices, fast, slow).iloc[slow:]
    series = prices.loc[weights.index].rename("asset")
    strategy = bt.Strategy(
        "SMA", [bt.algos.WeighTarget(weights.to_frame("asset")), bt.algos.Rebalance()]
    )
    kwargs = dict(integer_positions=False, progress_bar=False)
    if fee_bps > 0:
        rate = fee_bps / 10000.0
        kwargs["commissions"] = lambda q, p: abs(q) * p * rate
    test = bt.Backtest(strategy, series.to_frame(), **kwargs)
    with BT_LOCK:
        test.run()
    nav = test.strategy.prices.loc[weights.index]
    baseline = series / series.iloc[0] * 100
    hold_stats = summary(baseline)
    result = summary(nav)
    changes = weights.diff().fillna(weights.iloc[0])
    events = []
    for dt, delta in changes[changes != 0].items():
        events.append(
            {
                "date": dt.strftime("%Y-%m-%d"),
                "action": "全仓买入" if delta > 0 else "平仓转现金",
                "price": round(float(series.loc[dt]), 4),
                "weight": int(round(float(weights.loc[dt]) * 100)),
            }
        )
    active_intervals = max(len(weights) - 1, 1)
    invested = int(weights.iloc[:-1].sum())
    hold_ret = float(baseline.iloc[-1] - 100)
    result.update(
        dates=series.index.strftime("%Y-%m-%d").tolist(),
        trades=int(changes.abs().sum()),
        strategy=(nav / nav.iloc[0] * 100).round(4).tolist(),
        benchmark=baseline.round(4).tolist(),
        hold=hold_ret,
        holdDraw=hold_stats["draw"],
        holdMdd=float(hold_stats["mdd"]),
        excess=float(result["total"] - hold_ret),
        invested=invested,
        exposure=round(invested / active_intervals * 100, 2),
        feeBps=float(fee_bps),
        events=events,
        samples=len(prices),
        fast=fast,
        slow=slow,
    )
    return result
