import io
import pandas as pd
from src.storage.cache import Unavailable

LABELS = {
    "FEDFUNDS": ("联邦基金有效利率", "%"),
    "UNRATE": ("失业率", "%"),
    "CPIAUCSL": ("CPI 同比", "%"),
    "GDP": ("名义 GDP", "万亿美元"),
}


def transform(series, raw, months=36):
    values = pd.to_numeric(raw, errors="coerce").sort_index().dropna()
    if series == "CPIAUCSL":
        prior = values.copy()
        prior.index = prior.index + pd.DateOffset(years=1)
        values = (values / prior - 1).dropna() * 100
    if series == "GDP":
        values = values / 1000
    if len(values) < 2:
        raise Unavailable("可用观测期不足")
    cutoff = values.index.max() - pd.DateOffset(months=months - 1)
    windowed = values[values.index >= cutoff]
    return windowed if len(windowed) >= 2 else values.tail(2)


def series_data(market, key):
    packet = market.get(
        "FRED",
        "https://fred.stlouisfed.org/graph/fredgraph.csv",
        21600,
        params={"id": key},
        valid=lambda r: r.content.startswith(("observation_date," + key).encode()),
        note="FRED 公开序列，按原序列许可使用",
    )
    table = pd.read_csv(io.BytesIO(packet[0]), index_col=0, parse_dates=True)
    values = transform(key, table[key])
    return dict(
        key=key,
        title=LABELS[key][0],
        unit=LABELS[key][1],
        dates=values.index.strftime("%Y-%m").tolist(),
        values=values.round(4).tolist(),
    ), packet[1]
