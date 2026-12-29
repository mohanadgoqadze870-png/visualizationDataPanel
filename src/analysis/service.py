import json
import re
from datetime import datetime, UTC
import pandas as pd
from src.config import ROOT
from src.providers.market import Market
from src.storage.cache import Unavailable
from . import valuation, peers, sentiment, macro, backtest, portfolio


_LEGAL_STOPWORDS = {
    "inc", "corp", "corporation", "ltd", "limited", "plc", "holdings", "holding",
    "group", "company", "co", "trust", "etf", "fund", "class", "shares", "series",
    "the", "and", "of", "for", "new", "global", "international", "technologies",
    "technology", "systems", "solutions", "partners", "capital", "financial",
    "bancorp", "bank", "energy", "motors", "pharmaceuticals", "biosciences",
    "incorporated", "american", "united", "states", "usa", "adr", "spdr",
    "ishares", "vanguard", "invesco", "vaneck", "select", "sector", "index",
}

_EXTRA_KEYWORDS = {
    "SPY": ["s&p 500", "s&p500", "sp500", "spdr"],
    "VOO": ["s&p 500", "s&p500", "vanguard"],
    "QQQ": ["nasdaq 100", "nasdaq-100", "invesco qqq"],
    "GLD": ["gold", "bullion"],
    "TLT": ["treasury", "treasuries", "bond"],
    "SOXX": ["semiconductor", "chip"],
    "GOOGL": ["google", "alphabet"],
    "GOOG": ["google", "alphabet"],
    "META": ["meta", "facebook", "instagram", "whatsapp"],
    "AMZN": ["amazon", "aws"],
    "SPCX": ["spacex", "starlink", "space exploration"],
    "BRK.B": ["berkshire", "buffett"],
    "BRK.A": ["berkshire", "buffett"],
    "MSTR": ["microstrategy", "strategy"],
    "TSM": ["tsmc", "taiwan semiconductor"],
}


def _symbol_keywords(symbol: str) -> list[str]:
    from src.providers.symbols import _KNOWN_MAP

    kws = [symbol.lower()]
    if "." in symbol:
        kws.append(symbol.replace(".", "-").lower())
    if symbol in _EXTRA_KEYWORDS:
        kws.extend(_EXTRA_KEYWORDS[symbol])
    info = _KNOWN_MAP.get(symbol)
    if info:
        _, en, aliases = info
        for alias in aliases:
            if alias.isascii() and len(alias) >= 3:
                kws.append(alias.lower())
        for tok in re.findall(r"[A-Za-z0-9&'-]+", en or ""):
            tl = tok.lower().strip("'-")
            if len(tl) >= 3 and tl not in _LEGAL_STOPWORDS:
                kws.append(tl)
    return list(dict.fromkeys(kws))


def _headline_is_direct(title: str, keywords: list[str]) -> bool:
    tl = (title or "").lower()
    for kw in keywords:
        if len(kw) <= 3:
            if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", tl):
                return True
        elif kw in tl:
            return True
    return False


def ticker(value):
    if isinstance(value, str):
        s = value.strip()
        if s.startswith("^") or s.endswith("=F") or "=" in s:
            raise Unavailable(
                "暂不支持指数或期货代码（如 ^GSPC、GC=F）；请改用对应美股 ETF（如 SPY、QQQ、GLD）"
            )
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", value):
        raise Unavailable("股票代码格式不正确")
    return value


def analyze(cache, cfg, params):
    symbol = ticker(params.get("symbol", "NVDA"))
    module = params.get("module")
    market = Market(cfg, cache, symbol)
    sources = []
    warnings = []

    def add(meta, label):
        sources.append(
            dict(
                name=meta.source,
                at=meta.fetched_at.isoformat(),
                url=meta.endpoint,
                stale=meta.stale,
                label=label,
                note=meta.license_note,
            )
        )
        if meta.stale:
            warnings.append(label + " 使用过期缓存")

    def price(s, adjusted=True):
        frame, meta = Market(cfg, cache, s).prices()
        add(meta, s + " 日线")
        if meta.source != "Yahoo Finance":
            warnings.append("Yahoo 不可用，采用 Stock Analysis 日线")
        col = "复权收盘" if adjusted else "收盘"
        frame = frame.set_index("日期")
        values = pd.to_numeric(frame[col], errors="coerce")
        values.index = pd.to_datetime(values.index)
        values = values[~values.index.duplicated()].sort_index()
        if values.empty or (values <= 0).any() or values.isna().any():
            raise Unavailable(s + " 的" + col + "不完整，无法继续")
        return values.rename(s)

    def stats(s):
        values, meta = peers.statistics(Market(cfg, cache, ticker(s)))
        add(meta, s + " 财务指标")
        return values

    if module == "valuation":
        inputs = [
            float(params.get(k, v))
            for k, v in (("growth", 8), ("discount", 10), ("terminal", 2.5))
        ]
        values = stats(symbol)
        historical = price(symbol, False)
        try:
            result = valuation.dcf(values["fcf"], *inputs)
            result["dcfAvailable"] = True
        except Unavailable as exc:
            # Negative or missing FCF is a valid business fact (e.g. high-CapEx companies),
            # not a server failure: still return real valuation multiples without fabricating DCF.
            if values.get("fcf") is None or values["fcf"] <= 0:
                result = {
                    "dcfAvailable": False,
                    "dcfReason": str(exc),
                    "value": None,
                    "flows": [],
                    "present": [],
                    "residual": None,
                }
                warnings.append(str(exc))
            else:
                raise
        result.update(
            values,
            close=float(historical.iloc[-1]),
            date=str(historical.index[-1].date()),
            assumptions=inputs,
        )
    elif module == "peers":
        frame, meta = market.peers()
        add(meta, "同业名单")
        rows = [stats(symbol)]
        for s in frame["同业代码"].head(3):
            try:
                rows.append(stats(s))
            except (Unavailable, ValueError, IndexError, AttributeError):
                warnings.append(s + " 指标暂不可用")
        if len(rows) < 2:
            raise Unavailable("当前没有可用同业数据")
        result = dict(rows=rows, median=peers.benchmark(rows[1:]))
    elif module == "sentiment":
        frame, meta = market.news()
        add(meta, symbol + " 英文新闻")
        rows = frame.drop_duplicates(subset=["新闻标题"]).to_dict("records")
        tags = sentiment.classify([r["新闻标题"] for r in rows])
        zh_path = ROOT / "data/news_zh.json"
        try:
            zh_map = json.loads(zh_path.read_text()) if zh_path.exists() else {}
        except Exception:
            zh_map = {}
        kws = _symbol_keywords(symbol)
        for row, (label, confidence) in zip(rows, tags, strict=True):
            row.update(
                label=label,
                confidence=confidence * 100,
                direct=_headline_is_direct(row["新闻标题"], kws),
            )
            if zh_map.get(row["新闻标题"]):
                row["zh"] = zh_map[row["新闻标题"]]
        direct_rows = [r for r in rows if r["direct"]]
        direct_counts = {
            lbl: sum(r["label"] == lbl for r in direct_rows) for lbl in sentiment.LABELS
        }
        direct_net = (
            round((direct_counts["正面"] - direct_counts["负面"]) / len(direct_rows) * 100, 2)
            if direct_rows
            else None
        )
        if rows and len(direct_rows) / len(rows) < 0.4:
            warnings.append(
                f"直接提及 {symbol} 的标题仅 {len(direct_rows)}/{len(rows)} 条，其余多为行业/泛板块关联新闻，总净情绪易受大盘舆情稀释"
            )
        result = dict(
            rows=rows,
            counts={lbl: sum(x[0] == lbl for x in tags) for lbl in sentiment.LABELS},
            directCount=len(direct_rows),
            directCounts=direct_counts,
            directNet=direct_net,
        )
    elif module == "macro":
        series = []
        for key in macro.LABELS:
            try:
                data, meta = macro.series_data(market, key)
                add(meta, key)
                series.append(data)
            except Unavailable as exc:
                if "密钥" in str(exc) or "FRED_API_KEY" in str(exc):
                    raise
                warnings.append(key + " 暂不可用")
            except (KeyError, ValueError, IndexError):
                warnings.append(key + " 暂不可用")
        if not series:
            raise Unavailable("未能读取 FRED 数据，请稍后重试")
        result = dict(series=series)
    elif module == "backtest":
        pair = params.get("window", "5/15")
        if pair not in ("3/10", "5/15", "10/20"):
            raise Unavailable("请选择可用的均线组合")
        try:
            fee_bps = float(params.get("fee_bps", 0))
        except (TypeError, ValueError):
            raise Unavailable("交易成本参数格式不正确")
        result = backtest.simulate(price(symbol), *map(int, pair.split("/")), fee_bps=fee_bps)
    elif module == "portfolio":
        symbols = list(
            dict.fromkeys(
                ticker(t.strip().upper())
                for t in params.get("symbols", "NVDA,AAPL,MSFT").split(",")
                if t.strip()
            )
        )
        if not 2 <= len(symbols) <= 6:
            raise Unavailable("请输入 2–6 个不同股票代码，用逗号分开")
        valid_series = []
        for s in symbols:
            try:
                ser = price(s)
                if len(ser) < 21:
                    warnings.append(f"已跳过 {s}（可用交易日仅 {len(ser)} 天，少于 21 天）")
                    continue
                if ser.pct_change(fill_method=None).dropna().std() < 1e-9:
                    warnings.append(f"已跳过 {s}（区间内无价格波动）")
                    continue
                valid_series.append(ser)
            except Unavailable as exc:
                warnings.append(f"已跳过 {s}（{exc}）")
        if len(valid_series) < 2:
            raise Unavailable("有效行情标的不足 2 只，无法计算组合风险")
        # Drop misaligned outlier series by index if common trading days < 21
        while len(valid_series) > 2:
            if len(pd.concat(valid_series, axis=1).dropna()) >= 21:
                break
            drop_idx = max(
                range(len(valid_series)),
                key=lambda i: (
                    len(
                        pd.concat(
                            [s for j, s in enumerate(valid_series) if j != i], axis=1
                        ).dropna()
                    ),
                    -len(valid_series[i]),
                ),
            )
            dropped = valid_series.pop(drop_idx)
            warnings.append(f"已剔除 {dropped.name}（与其他标的共同交易日不足 21 天）")
        panel = pd.concat(valid_series, axis=1)
        result = portfolio.risk(panel, params.get("method", "risk"))
    else:
        raise Unavailable("未知模块")
    return dict(
        symbol=symbol,
        module=module,
        data=result,
        sources=sources,
        warnings=list(dict.fromkeys(warnings)),
        computed=datetime.now(UTC).isoformat(),
    )
