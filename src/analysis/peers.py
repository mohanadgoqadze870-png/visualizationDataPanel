import re
from datetime import datetime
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

_UPDATED_RE = re.compile(r"(?:Last\s+)?updated[:\s]+([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4})", re.I)


def number(raw):
    try:
        return float(raw.strip().replace(",", "").replace("$", "").replace("%", ""))
    except (ValueError, AttributeError):
        return None


def statistics(market):
    packet = market.stock("statistics")
    soup = html(packet)
    pairs = {
        r[0]: r[1]
        for table in soup.select("table")
        for r in cells(table)
        if len(r) == 2
    }
    values = {key: number(pairs.get(label)) for key, label in FIELDS.items()}
    if all(v is None for v in values.values()):
        raise Unavailable("缺少可比的财务指标")
    as_of = None
    m = _UPDATED_RE.search(soup.get_text(" ", strip=True))
    if m:
        try:
            as_of = datetime.strptime(m.group(1), "%b %d, %Y").date().isoformat()
        except ValueError:
            as_of = None
    out = dict(symbol=market.symbol, basis="TTM", **values)
    if as_of:
        out["as_of"] = as_of
    return out, packet[1]


def benchmark(others):
    out = {}
    for key in FIELDS:
        values = [r[key] for r in others if r.get(key) is not None]
        out[key] = median(values) if values else None
    return out
