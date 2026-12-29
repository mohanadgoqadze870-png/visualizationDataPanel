import json
import math
import re
from datetime import datetime, UTC
import pandas as pd
from src.config import ROOT
from src.providers.market import Market
from src.storage.cache import Unavailable
from . import valuation, peers, sentiment, macro, backtest, portfolio

_symbol_keywords = sentiment.symbol_keywords
_headline_is_direct = sentiment.headline_is_direct


def _parse_float(raw, name: str, default: float) -> float:
    if raw is None:
        return float(default)
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise Unavailable(f"{name} 参数格式不正确")
    try:
        val = float(raw)
    except (TypeError, ValueError):
        raise Unavailable(f"{name} 参数格式不正确") from None
    if not math.isfinite(val):
        raise Unavailable(f"{name} 参数格式不正确")
    return val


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
            _parse_float(params.get(k), label, v)
            for k, label, v in (
                ("growth", "增长率", 8),
                ("discount", "折现率", 10),
                ("terminal", "永续增长率", 2.5),
            )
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
        if not isinstance(pair, str) or pair not in ("3/10", "5/15", "10/20"):
            raise Unavailable("请选择可用的均线组合")
        fee_bps = _parse_float(params.get("fee_bps"), "交易成本", 0)
        if not (0 <= fee_bps <= 500):
            raise Unavailable("交易成本参数必须在 0–500 bps 之间")
        result = backtest.simulate(price(symbol), *map(int, pair.split("/")), fee_bps=fee_bps)
    elif module == "portfolio":
        raw_syms = params.get("symbols", "NVDA,AAPL,MSFT")
        if not isinstance(raw_syms, str):
            raise Unavailable("symbols 参数格式不正确，请传入逗号分隔的股票代码字符串")
        method = params.get("method", "risk")
        if not isinstance(method, str) or method not in ("risk", "hrp", "equal"):
            raise Unavailable("请选择可用的组合配置方法（risk / hrp / equal）")
        symbols = list(
            dict.fromkeys(
                ticker(t.strip().upper())
                for t in raw_syms.split(",")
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
        result = portfolio.risk(panel, method)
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
