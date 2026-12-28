import threading

import numpy as np
from src.storage.cache import Unavailable

BT_LOCK = threading.Lock()


def targets(prices, fast, slow):
    if not 1 <= fast < slow or len(prices) < slow + 5:
        raise Unavailable("行情不足，或短均线周期必须小于长均线周期")
    signal = prices.rolling(fast).mean() > prices.rolling(slow).mean()
    return signal.shift(1, fill_value=False).astype(float)


def summary(nav, initial_capital=None):
    base = float(nav.iloc[0]) if initial_capital is None else float(initial_capital)
    norm = nav / base * 100.0
    if initial_capital is not None:
        full = np.concatenate(([100.0], norm.to_numpy(dtype=float)))
        returns = np.diff(full) / full[:-1]
        vol = float(np.std(returns, ddof=1)) if len(returns) > 1 else 0.0
        mean_ret = float(np.mean(returns)) if len(returns) > 0 else 0.0
        peak = np.maximum(100.0, norm.cummax())
    else:
        ret_ser = norm.pct_change(fill_method=None).dropna()
        vol = float(ret_ser.std()) if len(ret_ser) > 1 else 0.0
        mean_ret = float(ret_ser.mean()) if len(ret_ser) > 0 else 0.0
        peak = norm.cummax()
    draw = norm / peak - 1.0
    return {
        "total": float(norm.iloc[-1] / 100.0 - 1.0) * 100.0,
        "sharpe": float(mean_ret / vol * np.sqrt(252)) if vol > 1e-10 else None,
        "mdd": float(draw.min() * 100.0),
        "draw": (draw * 100.0).round(4).tolist(),
        "strategy": norm.round(4).tolist(),
    }


def _run_once(weights, series, fee_bps):
    import bt

    strategy = bt.Strategy(
        "SMA", [bt.algos.WeighTarget(weights.to_frame("asset")), bt.algos.Rebalance()]
    )
    kwargs = dict(integer_positions=False, progress_bar=False)
    if fee_bps > 0:
        rate = fee_bps / 10000.0
        kwargs["commissions"] = lambda q, p, r=rate: abs(q) * p * r
    test = bt.Backtest(strategy, series.to_frame(), **kwargs)
    with BT_LOCK:
        test.run()
    # bt prepends the pre-trade initial equity (100.0) one step before weights.index[0].
    # Measuring from pre-trade capital ensures day-0 entry commissions are never cancelled out.
    pre_trade_capital = float(test.strategy.prices.iloc[0])
    nav = test.strategy.prices.loc[weights.index]
    return summary(nav, initial_capital=pre_trade_capital)


def simulate(prices, fast, slow, fee_bps=0.0):
    if not 0 <= fee_bps <= 100:
        raise Unavailable("单边交易成本需在 0% 至 1% 之间")
    fee_bps = float(fee_bps)
    weights = targets(prices, fast, slow).iloc[slow:]
    series = prices.loc[weights.index].rename("asset")

    # Run exact bt simulations for standard cost scenarios plus the selected fee rate
    scenario_bps = [0.0, 10.0, 25.0]
    if all(abs(fee_bps - b) > 1e-6 for b in scenario_bps):
        scenario_bps.append(fee_bps)
    scenario_runs = {b: _run_once(weights, series, b) for b in sorted(scenario_bps)}
    selected_key = min(scenario_runs, key=lambda b: abs(b - fee_bps))
    result = dict(scenario_runs[selected_key])
    zero_run = scenario_runs[0.0]

    labels = {
        0.0: "理论无摩擦（0.00%）",
        5.0: "低佣参考（0.05%）",
        10.0: "常规滑点与佣金（0.10%）",
        25.0: "高冲击压力测试（0.25%）",
    }
    cost_scenarios = []
    for b in (0.0, 10.0, 25.0):
        sc = scenario_runs[b]
        cost_scenarios.append(
            {
                "feeBps": b,
                "label": labels[b],
                "total": round(sc["total"], 4),
                "mdd": round(sc["mdd"], 4),
                "feeDrag": round(sc["total"] - zero_run["total"], 4),
                "active": abs(b - selected_key) < 1e-6,
            }
        )
    if all(not sc["active"] for sc in cost_scenarios):
        cost_scenarios.insert(
            0,
            {
                "feeBps": selected_key,
                "label": labels.get(selected_key, f"当前费率（{selected_key / 100:.2f}%）"),
                "total": round(result["total"], 4),
                "mdd": round(result["mdd"], 4),
                "feeDrag": round(result["total"] - zero_run["total"], 4),
                "active": True,
            },
        )

    baseline = series / series.iloc[0] * 100.0
    hold_stats = summary(baseline)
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
    hold_ret = float(baseline.iloc[-1] - 100.0)
    result.update(
        dates=series.index.strftime("%Y-%m-%d").tolist(),
        trades=int(changes.abs().sum()),
        benchmark=baseline.round(4).tolist(),
        hold=hold_ret,
        holdDraw=hold_stats["draw"],
        holdMdd=float(hold_stats["mdd"]),
        excess=float(result["total"] - hold_ret),
        invested=invested,
        exposure=round(invested / active_intervals * 100, 2),
        feeBps=selected_key,
        feeDrag=round(result["total"] - zero_run["total"], 4),
        costScenarios=cost_scenarios,
        events=events,
        samples=len(prices),
        fast=fast,
        slow=slow,
    )
    return result
