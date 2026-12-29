import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd

from src.analysis import llm_summary, macro, peers, portfolio, sentiment, valuation
from src.config import ROOT
from src.providers.edgar import Edgar
from src.providers.market import Market, parse_trade_date
from src.storage.cache import Unavailable
from src.storage.watchlist import load_watchlist

REPORT_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_watchlist\.md$")


@dataclass(frozen=True)
class ReportResult:
    path: Path
    date: str
    symbols: list[str]
    markdown: str
    sources: list[dict]
    warnings: list[str]
    ai_status: str
    ai_reason: str


def _fmt(val, suffix="", precision=2):
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return "—"
    try:
        return f"{float(val):,.{precision}f}{suffix}"
    except (TypeError, ValueError):
        return "—"


def _signed(val, suffix="%", precision=2):
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return "—"
    try:
        num = float(val)
        sign = "+" if num > 0 else ""
        return f"{sign}{num:,.{precision}f}{suffix}"
    except (TypeError, ValueError):
        return "—"


def _money(val):
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return "—"
    try:
        return f"${float(val):,.2f}"
    except (TypeError, ValueError):
        return "—"


def _add_source(sources, warnings, meta, label):
    sources.append(
        {
            "name": meta.source,
            "label": label,
            "at": meta.fetched_at.isoformat(),
            "url": meta.endpoint,
            "license": meta.license_note,
            "stale": bool(meta.stale),
        }
    )
    if meta.stale:
        warnings.append(f"{label} 使用过期缓存")


def _collect_symbol(cache, cfg, symbol, sources, warnings, *, as_of=None):
    market = Market(cfg, cache, symbol)
    edgar = Edgar(cfg, cache, symbol)
    ref_day = as_of or datetime.now(UTC).date()
    item = {"symbol": symbol, "errors": []}

    # 1. Prices & trend context
    try:
        frame, meta = market.prices()
        _add_source(sources, warnings, meta, f"{symbol} 日线")
        if meta.source != "Yahoo Finance":
            warnings.append(f"{symbol} Yahoo 不可用，已切换 Stock Analysis 日线")
        df = frame.set_index("日期")
        adj = pd.to_numeric(df["复权收盘"], errors="coerce").dropna()
        adj.index = pd.to_datetime(adj.index)
        adj = adj[~adj.index.duplicated()].sort_index()
        close_col = pd.to_numeric(df["收盘"], errors="coerce").dropna()
        close_col.index = pd.to_datetime(close_col.index)
        close_col = close_col[~close_col.index.duplicated()].sort_index()
        if len(adj) >= 2:
            item["price_series"] = adj.rename(symbol)
            item["last_date"] = str(adj.index[-1].date())
            item["start_date"] = str(adj.index[0].date())
            item["close"] = float(close_col.iloc[-1]) if not close_col.empty else float(adj.iloc[-1])
            item["day_chg"] = float((adj.iloc[-1] / adj.iloc[-2] - 1) * 100)
            item["window_chg"] = float((adj.iloc[-1] / adj.iloc[0] - 1) * 100)
            item["window_days"] = len(adj)
            peak = float(adj.max())
            trough = float(adj.min())
            item["window_high"] = float(close_col.max()) if not close_col.empty else peak
            item["window_low"] = float(close_col.min()) if not close_col.empty else trough
            item["from_high"] = float((adj.iloc[-1] / peak - 1) * 100) if peak > 0 else None
            if len(adj) >= 15:
                ma5 = float(adj.tail(5).mean())
                ma15 = float(adj.tail(15).mean())
                item["ma_state"] = "短均线在上（偏多）" if ma5 > ma15 else "短均线在下（偏弱）"
                item["ma_spread"] = float((ma5 / ma15 - 1) * 100)
    except Exception as exc:
        item["errors"].append(f"行情缺失：{exc}")

    # 2. Valuation & Financial stats
    try:
        stats, meta = peers.statistics(market)
        _add_source(sources, warnings, meta, f"{symbol} 财务统计")
        item["stats"] = stats
        if stats.get("fcf") and stats["fcf"] > 0:
            try:
                dcf = valuation.dcf(stats["fcf"], 8.0, 10.0, 2.5)
                item["dcf_value"] = dcf["value"]
                item["dcf_term_share"] = dcf["residual"] / dcf["value"] * 100
                if item.get("close"):
                    item["dcf_gap"] = (dcf["value"] / item["close"] - 1) * 100
            except Unavailable as exc:
                item["errors"].append(f"DCF 未计算：{exc}")
    except Exception as exc:
        item["errors"].append(f"估值/财务缺失：{exc}")

    # 3. Sentiment (FinBERT on English news headlines)
    try:
        news_df, meta = market.news()
        _add_source(sources, warnings, meta, f"{symbol} 英文新闻")
        dedup_news = news_df.drop_duplicates(subset=["新闻标题"]).to_dict("records")
        titles = [r["新闻标题"] for r in dedup_news]
        if titles:
            tags = sentiment.classify(titles)
            counts = {lbl: sum(t[0] == lbl for t in tags) for lbl in sentiment.LABELS}
            n = len(tags)
            pub_dates = []
            for r in dedup_news:
                raw_ts = str(r.get("发布时间") or "").strip()
                m = re.match(r"^(\d{4}-\d{2}-\d{2})", raw_ts)
                if m:
                    dt_obj = parse_trade_date(m.group(1), as_of=ref_day)
                    if dt_obj is not None:
                        pub_dates.append(dt_obj)
            latest_news_date = max(pub_dates) if pub_dates else None
            lag_days = (
                max(0, (ref_day - latest_news_date).days)
                if latest_news_date is not None
                else None
            )
            item["sentiment"] = {
                "total": n,
                "counts": counts,
                "net": (counts["正面"] - counts["负面"]) / n * 100,
                "latest_date": latest_news_date.isoformat() if latest_news_date else None,
                "lag_days": lag_days,
                "top_headlines": list(zip(dedup_news[:3], tags[:3], strict=True)),
            }
    except Exception as exc:
        item["errors"].append(f"新闻情绪缺失：{exc}")

    # 4. Insiders (Form 4, strictly within trailing 90 days)
    try:
        use_sec = bool(cfg.credentials.get("SEC_USER_AGENT"))
        ins_df = None
        meta = None
        if use_sec:
            try:
                ins_df, meta = edgar.form4(days=90, as_of=ref_day)
            except Exception as sec_exc:
                warnings.append(f"{symbol} SEC Form 4 暂不可用，降级为 Finviz 摘录：{sec_exc}")
        if ins_df is None:
            try:
                ins_df, meta = market.insiders(days=90, as_of=ref_day)
            except TypeError:
                ins_df, meta = market.insiders()
        _add_source(sources, warnings, meta, f"{symbol} Form 4 高管交易")
        from datetime import timedelta

        cutoff = ref_day - timedelta(days=90)
        raw_records = ins_df.to_dict("records")
        records = []
        for r in raw_records:
            dt = parse_trade_date(r.get("日期"), as_of=ref_day)
            if dt is None or dt < cutoff or dt > ref_day:
                continue
            rec = dict(r)
            rec["日期"] = dt.isoformat()
            records.append(rec)
        buys = [
            r
            for r in records
            if re.search(r"buy|purchase", str(r.get("交易", "")), re.I)
            or str(r.get("代码", "")).upper() == "P"
        ]
        sells = [
            r
            for r in records
            if re.search(r"sale|sell", str(r.get("交易", "")), re.I)
            or str(r.get("代码", "")).upper() == "S"
        ]
        coverage = ins_df.attrs.get(
            "coverage", "sec_official" if (use_sec and meta.source == "SEC EDGAR") else "excerpt"
        )
        item["insiders"] = {
            "total": len(records),
            "buys": len(buys),
            "sells": len(sells),
            "latest": records[:3],
            "coverage": coverage,
            "window_start": ins_df.attrs.get("window_start", cutoff.isoformat()),
            "window_end": ins_df.attrs.get("window_end", ref_day.isoformat()),
        }
    except Exception as exc:
        item["errors"].append(f"高管交易缺失：{exc}")

    # 5. 13F holders (dynamic CUSIP supported)
    try:
        h_df, meta = market.holders()
        _add_source(sources, warnings, meta, f"{symbol} 13F 机构持仓")
        recs = h_df.to_dict("records")
        if recs:
            item["holders"] = {
                "quarter_end": recs[0].get("报告期末", "—"),
                "count": len(recs),
                "top_holder": recs[0].get("机构", "—"),
                "top3": [r.get("机构", "—") for r in recs[:3]],
            }
    except Exception as exc:
        item["holders_note"] = str(exc)

    return item


def _collect_macro(cache, cfg, sources, warnings):
    market = Market(cfg, cache, "NVDA")
    series = []
    for key in macro.LABELS:
        try:
            data, meta = macro.series_data(market, key)
            _add_source(sources, warnings, meta, f"FRED {key}")
            series.append(data)
        except Exception as exc:
            warnings.append(f"宏观 {key} 缺失：{exc}")
    return series


def _build_signals(items, macro_series, port_summary):
    """Extract high-signal real-world observations for the top Morning Brief radar."""
    signals = []
    # Top mover
    priced = [it for it in items if it.get("day_chg") is not None]
    if priced:
        best = max(priced, key=lambda x: x["day_chg"])
        worst = min(priced, key=lambda x: x["day_chg"])
        if len(priced) >= 2:
            signals.append(
                f"**盘面表现**：最新交易日领涨 `{best['symbol']}`（{_signed(best['day_chg'])}），"
                f"相对偏弱 `{worst['symbol']}`（{_signed(worst['day_chg'])}）。"
            )
        else:
            signals.append(
                f"**盘面表现**：`{best['symbol']}` 最新收报 {_money(best['close'])}（{_signed(best['day_chg'])}）。"
            )

    for it in items:
        sym = it["symbol"]
        if it.get("from_high") is not None and it["from_high"] <= -15:
            signals.append(
                f"**深度回调关注（{sym}）**：当前收盘较近 {it['window_days']} 交易日高点回撤 {_fmt(it['from_high'], '%', 1)}，"
                f"5/15 日均线处于「{it.get('ma_state', '—')}」。"
            )
        ins = it.get("insiders")
        if ins and ins["buys"] > 0:
            cov_lbl = "SEC 官方申报" if ins.get("coverage") == "sec_official" else "Finviz 近 90 日摘录"
            signals.append(
                f"**近 90 天内部人主动买入（{sym}）**：{ins['window_start']} 至 {ins['window_end']}（{cov_lbl}）监控到 **{ins['buys']} 笔** 公开买入记录（共 {ins['total']} 笔申报），值得结合原文核查。"
            )
        sent = it.get("sentiment")
        if sent and abs(sent["net"]) >= 15:
            direction = "偏积极" if sent["net"] > 0 else "偏谨慎"
            lag_note = (
                f"；**注意：最新新闻已滞后 {sent['lag_days']} 天（{sent['latest_date']}），非近一周舆情**"
                if sent.get("lag_days") is not None and sent["lag_days"] >= 7
                else ""
            )
            signals.append(
                f"**舆情倾向明显（{sym}）**：近 {sent['total']} 条英文标题净情绪 {_signed(sent['net'], '%', 1)}（{direction}{lag_note}）。"
            )

    # Macro CPI watch
    for s in macro_series:
        if s["key"] == "CPIAUCSL":
            last = s["values"][-1]
            if last > 2.5:
                signals.append(
                    f"**宏观通胀约束**：美国最新 CPI 同比 **{last:.2f}%**（{s['dates'][-1]}），高于美联储 2.0% 目标 {_signed(last - 2.0, ' pct')}，对高估值成长股折现率形成约束。"
                )

    # Portfolio correlation watch
    if port_summary and len(port_summary["symbols"]) >= 2:
        syms = port_summary["symbols"]
        corr = port_summary["corr"]
        best_pair = max(
            ((corr[i][j], syms[i], syms[j]) for i in range(len(syms)) for j in range(i + 1, len(syms))),
            key=lambda x: x[0],
        )
        signals.append(
            f"**组合分散化**：风险平价模拟组合波动率 **{_fmt(port_summary['vol'], '%')}**（等权 {_fmt(port_summary.get('equalVol'), '%')}，"
            f"分散化系数 {_fmt(port_summary.get('diversificationRatio'), '×')}）；相关性最高对为 `{best_pair[1]}/{best_pair[2]}`（{best_pair[0]:.2f}）。"
        )
    return signals


def generate_watchlist_report(
    cache,
    cfg,
    symbols=None,
    *,
    report_date: date | None = None,
    include_ai: bool = True,
    ai_transport=None,
) -> ReportResult:
    """Generate an editorial-grade daily Chinese watchlist research brief."""
    ref_day = report_date or datetime.now(UTC).date()
    day = ref_day.isoformat()
    tickers = list(symbols) if symbols else load_watchlist(cfg.root)
    sources: list[dict] = []
    warnings: list[str] = []

    items = [_collect_symbol(cache, cfg, sym, sources, warnings, as_of=ref_day) for sym in tickers]
    macro_series = _collect_macro(cache, cfg, sources, warnings)

    # Portfolio summary across available price series (gracefully skip short/flat outliers)
    port_summary = None
    price_cols = []
    for it in items:
        ser = it.get("price_series")
        if ser is None:
            continue
        if len(ser) < 21:
            warnings.append(f"组合风险已跳过 {it['symbol']}（交易日仅 {len(ser)} 天）")
            continue
        if ser.pct_change(fill_method=None).dropna().std() < 1e-9:
            warnings.append(f"组合风险已跳过 {it['symbol']}（无价格波动）")
            continue
        price_cols.append(ser)
    while len(price_cols) > 2:
        if len(pd.concat(price_cols, axis=1).dropna()) >= 21:
            break
        drop_idx = max(
            range(len(price_cols)),
            key=lambda i: (
                len(
                    pd.concat(
                        [s for j, s in enumerate(price_cols) if j != i], axis=1
                    ).dropna()
                ),
                -len(price_cols[i]),
            ),
        )
        dropped = price_cols.pop(drop_idx)
        warnings.append(f"组合风险已剔除 {dropped.name}（共同交易日不足 21 天）")
    if len(price_cols) >= 2:
        try:
            panel = pd.concat(price_cols, axis=1)
            port_summary = portfolio.risk(panel, "risk")
        except Exception as exc:
            warnings.append(f"组合风险未计算：{exc}")

    now_str = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    close_dates = [it["last_date"] for it in items if it.get("last_date")]
    latest_close = max(close_dates) if close_dates else "—"
    signals = _build_signals(items, macro_series, port_summary)

    # Build main structured body sections
    header_lines = [
        f"# 美股自选股投研晨报 · {day}",
        "",
        f"> **覆盖标的**：{' · '.join(tickers)}　｜　**生成时间**：{now_str}　｜　**美股最新已收盘交易日**：`{latest_close}`（美东时间；次日北京时间 05:00 后产出上一交易日收盘数据）",
        "> **合规声明**：本报告由本地研究终端自动汇总，仅供个人研究参考，不构成任何投资建议；历史与回测表现不代表未来收益；13F 机构持仓存在约 45 天披露滞后；缺失字段标为 `—`，绝不编造估算值。",
        "",
        "## 一、今日核心速览与异动雷达",
        "",
    ]
    if signals:
        for sig in signals:
            header_lines.append(f"- {sig}")
    else:
        header_lines.append("- 本次未检测到显著异动，请结合下方逐股数据核查。")

    body_lines = [
        "",
        "## 二、自选股核心仪表盘",
        "",
        "| 标的 | 最新收盘 | 单日涨跌 | 区间涨跌 | 距高点回撤 | 5/15日均线 | PE / 预期PE | 净利率 | 简化DCF (空间) | 标题净情绪 | Form 4 |",
        "|---|---:|---:|---:|---:|---|---|---:|---:|---:|---|",
    ]
    for it in items:
        st = it.get("stats") or {}
        sent = it.get("sentiment")
        ins = it.get("insiders")
        pe_txt = f"{_fmt(st.get('pe'), '×')} / {_fmt(st.get('forward'), '×')}"
        dcf_txt = (
            f"{_money(it['dcf_value'])} ({_signed(it.get('dcf_gap'), '%', 0)})"
            if it.get("dcf_value")
            else "—"
        )
        sent_txt = _signed(sent["net"], "%", 1) if sent else "—"
        if ins is None:
            ins_txt = "—"
        elif ins["total"] == 0:
            ins_txt = "近90日无交易"
        else:
            ins_txt = f"{ins['buys']}买 / {ins['sells']}卖"
        ma_short = "多头" if "偏多" in (it.get("ma_state") or "") else ("偏弱" if it.get("ma_state") else "—")
        body_lines.append(
            f"| **{it['symbol']}** | {_money(it.get('close'))} | {_signed(it.get('day_chg'))} | "
            f"{_signed(it.get('window_chg'))} | {_fmt(it.get('from_high'), '%', 1)} | {ma_short} | "
            f"{pe_txt} | {_fmt(st.get('margin'), '%')} | {dcf_txt} | {sent_txt} | {ins_txt} |"
        )

    body_lines.extend(["", "## 三、逐股深度拆解", ""])
    for it in items:
        sym = it["symbol"]
        st = it.get("stats") or {}
        sent = it.get("sentiment")
        ins = it.get("insiders")
        hld = it.get("holders")

        body_lines.extend(
            [
                f"### {sym} · 最新已收盘交易日 {it.get('last_date', '—')}",
                "",
                "| 维度 | 核心指标与现实解读 |",
                "|---|---|",
                f"| **行情与趋势** | 收盘 **{_money(it.get('close'))}**（单日 {_signed(it.get('day_chg'))}，近 {it.get('window_days', '—')} 日 {_signed(it.get('window_chg'))}）；"
                f"区间范围 {_money(it.get('window_low'))}–{_money(it.get('window_high'))}，距高点 {_fmt(it.get('from_high'), '%', 1)}；"
                f"5/15 日均线：{it.get('ma_state', '—')} |",
                f"| **估值与盈利** | PE {_fmt(st.get('pe'), '×')}（预期 {_fmt(st.get('forward'), '×')}） · PS {_fmt(st.get('ps'), '×')} · "
                f"净利率 {_fmt(st.get('margin'), '%')} · ROE {_fmt(st.get('roe'), '%')} · EPS {_money(st.get('eps'))} · FCF/股 {_money(st.get('fcf'))} |",
            ]
        )
        if it.get("dcf_value"):
            dcf_line = (
                f"参考估值 **{_money(it['dcf_value'])}/股**（相对现价 {_signed(it.get('dcf_gap'), '%', 1)}），"
                f"终值占比 {_fmt(it['dcf_term_share'], '%', 1)}（默认 8%/10%/2.5%，终值占比 >70% 时对假设高度敏感）"
            )
        else:
            dcf_line = "未计算（每股自由现金流缺失或非正，不填估算值）"
        body_lines.append(f"| **DCF 情景参考** | {dcf_line} |")

        if sent:
            c = sent["counts"]
            small_note = "；**样本不足 5 条，统计代表性弱**" if sent["total"] < 5 else ""
            lag_note = (
                f"；**最新新闻距今已 {sent['lag_days']} 天（{sent['latest_date']}），非近一周舆情**"
                if sent.get("lag_days") is not None and sent["lag_days"] >= 7
                else ""
            )
            body_lines.append(
                f"| **新闻情绪 (FinBERT)** | 样本 {sent['total']} 条英文标题：正面 {c['正面']} / 负面 {c['负面']} / 中性 {c['中性']}，"
                f"净情绪 **{_signed(sent['net'], '%', 1)}**（仅识别英文标题字面语气{small_note}{lag_note}） |"
            )
        else:
            body_lines.append("| **新闻情绪 (FinBERT)** | 数据缺失 |")

        if ins is not None:
            cov_txt = "SEC 官方" if ins.get("coverage") == "sec_official" else "Finviz 摘录"
            win_txt = f"{ins['window_start']} 至 {ins['window_end']}"
            if ins["total"] == 0:
                body_lines.append(
                    f"| **高管交易 (Form 4)** | 近 90 天（{win_txt}，{cov_txt}）未检索到已成交非衍生品买卖申报 |"
                )
            else:
                latest_txt = "；".join(
                    f"{r.get('日期', '—')} {r.get('姓名', '—')}({r.get('交易', '—')} {r.get('股数', '—')}股@{r.get('每股美元', '—')})"
                    for r in ins["latest"][:2]
                )
                body_lines.append(
                    f"| **高管交易 (Form 4)** | 近 90 天（{win_txt}，{cov_txt}）共 {ins['total']} 笔（买入 **{ins['buys']}** / 卖出 **{ins['sells']}**，滞后 ≤2 交易日，注意区分 10b5-1 常规减持）；"
                    f"最近：{latest_txt} |"
                )
        else:
            body_lines.append("| **高管交易 (Form 4)** | 数据缺失 |")

        if hld:
            top3 = "、".join(hld["top3"])
            body_lines.append(
                f"| **机构持仓 (13F)** | 报告期末 **{hld['quarter_end']}**（滞后约 45 天），已载入 {hld['count']} 家机构；"
                f"头部机构：{top3} |"
            )
        else:
            body_lines.append(f"| **机构持仓 (13F)** | {it.get('holders_note', '暂不可用')} |")

        if sent and sent["top_headlines"]:
            body_lines.append("")
            body_lines.append("**重点英文标题摘录（FinBERT 推理）**：")
            for row, (lbl, conf) in sent["top_headlines"]:
                title = row["新闻标题"] if isinstance(row, dict) else str(row)
                pub = row.get("发布时间") if isinstance(row, dict) else None
                outlet = row.get("媒体") if isinstance(row, dict) else None
                href = row.get("原文") if isinstance(row, dict) else None
                meta_bits = [x for x in (pub, outlet) if x]
                meta_prefix = f" · {' / '.join(meta_bits)}" if meta_bits else ""
                title_part = f"[{title}]({href})" if href and str(href).startswith(("http://", "https://")) else title
                body_lines.append(f"- `{lbl} {conf * 100:.0f}%`{meta_prefix} — {title_part}")

        if it["errors"]:
            body_lines.append("")
            body_lines.append(f"> **缺失/降级说明**：{'；'.join(it['errors'])}")
        body_lines.append("")

    body_lines.extend(["## 四、美国宏观环境（FRED）", ""])
    if macro_series:
        body_lines.extend(
            [
                "| 指标 | 最新值 | 观测期 | 较上期 | 较一年前 | 投研含义与发布滞后 |",
                "|---|---:|---|---:|---:|---|",
            ]
        )
        macro_notes = {
            "FEDFUNDS": "货币政策基准锚；直接影响无风险利率与估值折现率（月均值）",
            "UNRATE": "劳动力市场景气度；快速走高常预示放缓风险（月度季调）",
            "CPIAUCSL": "通胀核心指标；偏离美联储 2.0% 目标制约降息空间（月度同比）",
            "GDP": "宏观名义总需求规模（季度季调折年率，初值滞后约 1 个月）",
        }
        for s in macro_series:
            vals = s["values"]
            last, prev = vals[-1], vals[-2]
            diff = last - prev
            step = 4 if s["key"] == "GDP" else 12
            yoy = (
                ((last / vals[-1 - step] - 1) * 100 if s["key"] == "GDP" else last - vals[-1 - step])
                if len(vals) > step
                else None
            )
            unit = s["unit"]
            val_txt = f"${last:,.2f} 万亿" if unit == "万亿美元" else f"{last:.2f}%"
            diff_txt = _signed(diff, " 万亿" if unit == "万亿美元" else " pct")
            yoy_txt = (
                _signed(yoy, "%", 1) if (yoy is not None and s["key"] == "GDP")
                else (_signed(yoy, " pct") if yoy is not None else "—")
            )
            note = macro_notes.get(s["key"], "官方历史观测值")
            if s["key"] == "CPIAUCSL":
                note = f"偏离 2.0% 目标 **{_signed(last - 2.0, ' pct')}**；{note}"
            body_lines.append(
                f"| **{s['title']}** | {val_txt} | {s['dates'][-1]} | {diff_txt} | {yoy_txt} | {note} |"
            )
    else:
        body_lines.append("> 宏观数据暂不可用，未填估算值。")

    body_lines.extend(["", "## 五、自选股组合收益与风险参考（skfolio 风险平价）", ""])
    if port_summary:
        body_lines.extend(
            [
                f"> **样本窗口**：{port_summary['start']} 至 {port_summary['end']}（{port_summary['samples']} 个共同交易日）",
                f"- **样本内表现**：模拟组合区间收益 **{_signed(port_summary.get('totalReturn'))}**（等权基准 {_signed(port_summary.get('equalReturn'))}），"
                f"最大回撤 **{_fmt(port_summary.get('mdd'), '%')}**，年化夏普 **{_fmt(port_summary.get('sharpe'))}**。",
                f"- **分散化效果**：组合年化波动率 **{_fmt(port_summary['vol'], '%')}**（等权 {_fmt(port_summary.get('equalVol'), '%')}），"
                f"分散化系数 **{_fmt(port_summary.get('diversificationRatio'), '×')}**。",
                "",
                "| 标的 | 模拟权重 | 区间收益 | 个股年化波动 | 风险贡献占比 | 风险/权重比 |",
                "|---|---:|---:|---:|---:|---:|",
            ]
        )
        ind_rets = port_summary.get("individualReturn") or [None] * len(port_summary["symbols"])
        for sym, w, r, vol, rc in zip(
            port_summary["symbols"],
            port_summary["weights"],
            ind_rets,
            port_summary["individual"],
            port_summary["contribution"],
            strict=True,
        ):
            rw = f"{rc / w:.2f}×" if w > 0.01 else "—"
            body_lines.append(
                f"| **{sym}** | {_fmt(w, '%')} | {_signed(r)} | {_fmt(vol, '%')} | {_fmt(rc, '%')} | {rw} |"
            )
        body_lines.extend(["", "> 风险平价按风险均衡分配权重（不追逐历史涨幅）；样本内模拟仅供参考，非投资建议。"])
    else:
        body_lines.append("> 可用共同行情标的不足 2 只或计算失败，跳过组合拆解。")

    dedup_warnings = list(dict.fromkeys(warnings))
    if dedup_warnings:
        body_lines.extend(["", "## 六、数据降级与异常记录", ""])
        for w in dedup_warnings:
            body_lines.append(f"- {w}")

    # Deduplicated SourceMeta table with compact clickable markdown links
    seen_src = set()
    uniq_sources = []
    for s in sources:
        k = (s["name"], s["label"], s["url"])
        if k not in seen_src:
            seen_src.add(k)
            uniq_sources.append(s)

    src_num = "七" if dedup_warnings else "六"
    body_lines.extend(
        [
            "",
            f"## {src_num}、数据来源与时效标注（SourceMeta）",
            "",
            "| 数据项 | 来源 | 抓取时间 (UTC) | 状态 | 许可与说明 | 原始接口 |",
            "|---|---|---|---|---|---|",
        ]
    )
    for s in uniq_sources:
        state = "过期缓存" if s["stale"] else "有效"
        body_lines.append(
            f"| {s['label']} | {s['name']} | {s['at'][:16].replace('T', ' ')} | {state} | {s['license']} | [查看来源]({s['url']}) |"
        )

    rule_markdown = "\n".join(header_lines + body_lines).strip() + "\n"

    # Optional D4 AI summary strictly over already-generated rule report — placed right near the top for readability!
    if include_ai:
        ai_res = llm_summary.summarize(rule_markdown, cfg, transport=ai_transport)
    else:
        ai_res = llm_summary.SummaryResult(
            text=None, model=cfg.model, status="skipped", reason="已关闭 AI 摘要选项"
        )

    ai_block = llm_summary.format_ai_section(ai_res).strip()
    full_markdown = (
        "\n".join(header_lines).strip()
        + "\n\n"
        + ai_block
        + "\n\n"
        + "\n".join(body_lines).strip()
        + "\n"
    )

    out_dir = cfg.root / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{day}_watchlist.md"
    tmp = out_path.with_suffix(".tmp")
    tmp.write_text(full_markdown, encoding="utf8")
    tmp.replace(out_path)

    return ReportResult(
        path=out_path,
        date=day,
        symbols=tickers,
        markdown=full_markdown,
        sources=uniq_sources,
        warnings=dedup_warnings,
        ai_status=ai_res.status,
        ai_reason=ai_res.reason,
    )


def list_reports(root=None):
    folder = Path(ROOT if root is None else root) / "reports"
    if not folder.is_dir():
        return []
    out = []
    for p in sorted(folder.glob("*_watchlist.md"), reverse=True):
        if not REPORT_NAME_RE.fullmatch(p.name):
            continue
        stat = p.stat()
        out.append(
            {
                "name": p.name,
                "date": p.name[:10],
                "size": stat.st_size,
                "updated_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
            }
        )
    return out


def read_report(name, root=None):
    if not isinstance(name, str) or not REPORT_NAME_RE.fullmatch(name):
        raise ValueError("报告文件名不正确")
    path = Path(ROOT if root is None else root) / "reports" / name
    if not path.is_file():
        raise FileNotFoundError("未找到对应日报文件")
    return path.read_text(encoding="utf8")
