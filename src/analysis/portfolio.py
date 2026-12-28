import numpy as np
from src.storage.cache import Unavailable


def risk(panel, method):
    from skfolio.optimization import RiskBudgeting, HierarchicalRiskParity

    prices = panel.sort_index().dropna()
    if len(prices) < 21 or prices.shape[1] < 2:
        raise Unavailable("至少需要两只股票、21 个共同交易日")
    returns = prices.pct_change(fill_method=None).dropna()
    if (returns.std() < 1e-9).any():
        raise Unavailable("存在无波动序列，无法估计风险贡献")
    cov = returns.cov().to_numpy() * 252
    if method == "equal":
        w = np.ones(len(cov)) / len(cov)
    elif method == "hrp":
        from skfolio.cluster import HierarchicalClustering

        # With just two assets the automatic cluster-count search has no candidates.
        clustering = HierarchicalClustering(max_clusters=2) if len(cov) == 2 else None
        w = (
            HierarchicalRiskParity(hierarchical_clustering_estimator=clustering)
            .fit(returns)
            .weights_
        )
    elif method == "risk":
        w = RiskBudgeting(solver="CLARABEL").fit(returns).weights_
    else:
        raise Unavailable("未知组合方法")
    w = np.asarray(w, dtype=float)
    if not np.isfinite(w).all() or w.min() < -1e-5 or w.sum() <= 0:
        raise Unavailable("权重无法收敛，请更换标的")
    w = w.clip(0)
    w = w / w.sum()
    variance = float(w @ cov @ w)
    if variance < 1e-14:
        raise Unavailable("样本风险过低，无法计算风险贡献")
    indiv_vol = np.sqrt(cov.diagonal())
    port_vol = float(np.sqrt(variance))
    weighted_vol = float(w @ indiv_vol)
    eq_w = np.ones(len(cov)) / len(cov)
    equal_vol = float(np.sqrt(float(eq_w @ cov @ eq_w)))

    # In-sample simulated portfolio performance (daily rebalanced to target weights)
    ret_mat = returns.to_numpy(dtype=float)
    port_daily = ret_mat @ w
    eq_daily = ret_mat @ eq_w
    port_nav = np.concatenate(([100.0], 100.0 * np.cumprod(1.0 + port_daily)))
    eq_nav = np.concatenate(([100.0], 100.0 * np.cumprod(1.0 + eq_daily)))
    running_max = np.maximum.accumulate(port_nav)
    port_mdd = float(np.min(port_nav / running_max - 1.0) * 100)
    total_ret = float(port_nav[-1] - 100.0)
    eq_total_ret = float(eq_nav[-1] - 100.0)
    n_days = len(returns)
    annual_ret = (
        float(((port_nav[-1] / 100.0) ** (252.0 / n_days) - 1.0) * 100)
        if port_nav[-1] > 0 and n_days > 0
        else None
    )
    daily_std = float(np.std(port_daily, ddof=1)) if n_days > 1 else 0.0
    sharpe = (
        float(np.mean(port_daily) / daily_std * np.sqrt(252.0))
        if daily_std > 1e-10
        else None
    )
    indiv_ret = ((prices.iloc[-1] / prices.iloc[0] - 1.0) * 100).tolist()
    return dict(
        symbols=list(panel.columns),
        weights=(w * 100).tolist(),
        corr=returns.corr().round(4).values.tolist(),
        vol=port_vol * 100,
        weightedVol=weighted_vol * 100,
        equalVol=equal_vol * 100,
        diversificationRatio=round(weighted_vol / port_vol, 4),
        totalReturn=round(total_ret, 4),
        equalReturn=round(eq_total_ret, 4),
        annualReturn=round(annual_ret, 4) if annual_ret is not None else None,
        mdd=round(port_mdd, 4),
        sharpe=round(sharpe, 4) if sharpe is not None else None,
        dates=prices.index.strftime("%Y-%m-%d").tolist(),
        nav=np.round(port_nav, 4).tolist(),
        equalNav=np.round(eq_nav, 4).tolist(),
        individualReturn=[round(float(x), 4) for x in indiv_ret],
        individual=(indiv_vol * 100).tolist(),
        contribution=(w * (cov @ w) / variance * 100).tolist(),
        samples=n_days,
        start=str(prices.index[0].date()),
        end=str(prices.index[-1].date()),
    )
