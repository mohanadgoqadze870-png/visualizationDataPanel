import math
from src.storage.cache import Unavailable


def dcf(fcf, growth, rate, terminal):
    """Simplified 5-year per-share cash flow scenario, rates in percent."""
    if fcf is None or not math.isfinite(fcf) or fcf <= 0:
        raise Unavailable("每股自由现金流缺失或非正，未计算永续增长估值")
    if not (
        -30 <= growth <= 50
        and 3 <= rate <= 30
        and -5 <= terminal <= 8
        and rate > terminal
    ):
        raise Unavailable("折现率须高于永续增长率，请检查假设范围")
    g, r, t = growth / 100, rate / 100, terminal / 100
    flows = [fcf * (1 + g) ** n for n in range(1, 6)]
    present = [v / (1 + r) ** n for n, v in enumerate(flows, 1)]
    residual = present[-1] * (1 + t) / (r - t)
    return dict(
        value=sum(present) + residual, flows=flows, present=present, residual=residual
    )
