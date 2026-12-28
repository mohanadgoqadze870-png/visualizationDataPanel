from statistics import median
from src.providers.market import cells, html
from src.storage.cache import Unavailable

FIELDS = {
    "pe": "PE Ratio",
    "forward": "Forward PE",
    "ps": "PS Ratio",
    "roe": "Return on Equity (ROE)",
    "margin": "Profit Margin",
    "change": "52-Week Price Change",
    "fcf": "FCF Per Share",
    "eps": "Earnings Per Share (EPS)",
}


def number(raw):
    try:
        return float(raw.strip().replace(",", "").replace("$", "").replace("%", ""))
    except (ValueError, AttributeError):
        return None


def statistics(market):
    packet = market.stock("statistics")
    pairs = {
        r[0]: r[1]
        for table in html(packet).select("table")
        for r in cells(table)
        if len(r) == 2
    }
    values = {key: number(pairs.get(label)) for key, label in FIELDS.items()}
    if all(v is None for v in values.values()):
        raise Unavailable("缺少可比的财务指标")
    return dict(symbol=market.symbol, **values), packet[1]


def benchmark(others):
    out = {}
    for key in FIELDS:
        values = [r[key] for r in others if r.get(key) is not None]
        out[key] = median(values) if values else None
    return out
