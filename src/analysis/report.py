import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd

from src.analysis import llm_summary, macro, peers, portfolio, sentiment, valuation
from src.config import ROOT
from src.providers.market import Market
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


def _collect_symbol(cache, cfg, symbol, sources, warnings):
    market = Market(cfg, cache, symbol)
    item = {"symbol": symbol, "errors": []}

    # 1. Prices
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
            item["close"] = float(close_col.iloc[-1]) if not close_col.empty else float(adj.iloc[-1])
            item["day_chg"] = float((adj.iloc[-1] / adj.iloc[-2] - 1) * 100)
            item["window_chg"] = float((adj.iloc[-1] / adj.iloc[0] - 1) * 100)
            item["window_days"] = len(adj)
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
            except Unavailable as exc:
                item["errors"].append(f"DCF 未计算：{exc}")
    except Exception as exc:
        item["errors"].append(f"估值/财务缺失：{exc}")

    # 3. Sentiment (FinBERT on English news headlines)
    try:
        news_df, meta = market.news()
        _add_source(sources, warnings, meta, f"{symbol} 英文新闻")
        titles = news_df["新闻标题"].drop_duplicates().tolist()
        if titles:
            tags = sentiment.classify(titles)
            counts = {lbl: sum(t[0] == lbl for t in tags) for lbl in sentiment.LABELS}
            n = len(tags)
            item["sentiment"] = {
                "total": n,
                "counts": counts,
                "net": (counts["正面"] - counts["负面"]) / n * 100,
                "top_headlines": list(zip(titles[:3], tags[:3], strict=True)),
            }
    except Exception as exc:
        item["errors"].append(f"新闻情绪缺失：{exc}")

    # 4. Insiders (Form 4)
    try:
        ins_df, meta = market.insiders()
        _add_source(sources, warnings, meta, f"{symbol} Form 4 高管交易")
        records = ins_df.to_dict("records")
        buys = [r for r in records if re.search(r"buy|purchase", str(r.get("交易", "")), re.I)]
        sells = [r for r in records if re.search(r"sale|sell", str(r.get("交易", "")), re.I)]
        item["insiders"] = {
            "total": len(records),
            "buys": len(buys),
            "sells": len(sells),
            "latest": records[:3],
        }
    except Exception as exc:
        item["errors"].append(f"高管交易缺失：{exc}")

    # 5. 13F holders (optional CUSIP coverage)
    try:
        h_df, meta = market.holders()
        _add_source(sources, warnings, meta, f"{symbol} 13F 机构持仓")
        recs = h_df.to_dict("records")
        if recs:
            item["holders"] = {
                "quarter_end": recs[0].get("报告期末", "—"),
                "count": len(recs),
                "top_holder": recs[0].get("机构", "—"),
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


def generate_watchlist_report(
    cache,
    cfg,
    symbols=None,
    *,
    report_date: date | None = None,
    include_ai: bool = True,
    ai_transport=None,
) -> ReportResult:
    """Generate daily Chinese watchlist research report at reports/YYYY-MM-DD_watchlist.md."""
    day = (report_date or datetime.now(UTC).date()).isoformat()
    tickers = list(symbols) if symbols else load_watchlist(cfg.root)
    sources: list[dict] = []
    warnings: list[str] = []

    items = [_collect_symbol(cache, cfg, sym, sources, warnings) for sym in tickers]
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
        shortest = min(price_cols, key=len)
        warnings.append(f"组合风险已剔除 {shortest.name}（共同交易日不足 21 天）")
        price_cols.remove(shortest)
    if len(price_cols) >= 2:
        try:
            panel = pd.concat(price_cols, axis=1)
            port_summary = portfolio.risk(panel, "risk")
        except Exception as exc:
            warnings.append(f"组合风险未计算：{exc}")

    now_str = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    lines = [
        f"# 美股自选股每日研究报告（{day}）",
        "",
        f"> 生成时间：{now_str} · 自选股：{', '.join(tickers)}",
        "> **合规声明**：本报告由本地研究终端自动汇总，仅供个人研究参考，不构成任何投资建议；回测与历史数据不代表未来收益；13F 机构持仓存在约 45 天披露滞后；缺失字段标为 `—`，绝不编造估算值。",
        "",
        "## 一、自选股核心概览",
        "",
        "| 股票 | 最新收盘 | 日涨跌 | 区间涨跌 | 市盈率 (PE) | 净利率 | DCF 参考 (8%/10%/2.5%) | 标题净情绪 | Form 4 买/卖 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    for it in items:
        st = it.get("stats") or {}
        sent = it.get("sentiment")
        ins = it.get("insiders")
        sent_txt = _signed(sent["net"], "%", 1) if sent else "—"
        ins_txt = f"{ins['buys']}买 / {ins['sells']}卖" if ins else "—"
        lines.append(
            f"| **{it['symbol']}** | {_money(it.get('close'))} | {_signed(it.get('day_chg'))} | "
            f"{_signed(it.get('window_chg'))} | {_fmt(st.get('pe'), '×')} | {_fmt(st.get('margin'), '%')} | "
            f"{_money(it.get('dcf_value'))} | {sent_txt} | {ins_txt} |"
        )

    lines.extend(["", "## 二、逐股投研拆解", ""])
    for it in items:
        sym = it["symbol"]
        st = it.get("stats") or {}
        sent = it.get("sentiment")
        ins = it.get("insiders")
        hld = it.get("holders")
        lines.append(f"### {sym}")
        lines.append(
            f"- **行情**：最近收盘 {_money(it.get('close'))}（截止 {it.get('last_date', '—')}），"
            f"单日 {_signed(it.get('day_chg'))}，近 {it.get('window_days', '—')} 交易日累计 {_signed(it.get('window_chg'))}。"
        )
        dcf_note = (
            f"简化 DCF 参考 {_money(it['dcf_value'])}（终值占比 {_fmt(it['dcf_term_share'], '%', 1)}，默认假设 8%/10%/2.5%）"
            if it.get("dcf_value")
            else "简化 DCF 未计算（自由现金流缺失或非正）"
        )
        lines.append(
            f"- **估值与财务**：PE {_fmt(st.get('pe'), '×')} · 预期 PE {_fmt(st.get('forward'), '×')} · "
            f"PS {_fmt(st.get('ps'), '×')} · 净利率 {_fmt(st.get('margin'), '%')} · ROE {_fmt(st.get('roe'), '%')} · {dcf_note}。"
        )
        if sent:
            c = sent["counts"]
            small_note = "；样本不足 5 条，统计参考性较弱" if sent["total"] < 5 else ""
            lines.append(
                f"- **新闻情绪（FinBERT 英文标题）**：样本 {sent['total']} 条，"
                f"正面 {c['正面']} / 负面 {c['负面']} / 中性 {c['中性']}，净情绪 {_signed(sent['net'], '%', 1)}"
                f"（仅识别英文标题字面语气，不含正文{small_note}）。"
            )
            for title, (lbl, conf) in sent["top_headlines"]:
                lines.append(f"  - [{lbl} {conf * 100:.0f}%] {title}")
        else:
            lines.append("- **新闻情绪**：数据缺失。")
        if ins:
            lines.append(
                f"- **高管异动（Form 4，滞后 ≤2 交易日）**：共 {ins['total']} 条申报（买入 {ins['buys']} 笔 / 卖出 {ins['sells']} 笔，已排除拟售公告；注意高管常规卖出常属 10b5-1 预设减持计划）。"
            )
            for rec in ins["latest"]:
                lines.append(
                    f"  - {rec.get('日期', '—')} · {rec.get('姓名', '—')}（{rec.get('身份', '—')}）· "
                    f"{rec.get('交易', '—')} · {rec.get('股数', '—')} 股 @ {rec.get('每股美元', '—')}"
                )
        else:
            lines.append("- **高管异动（Form 4）**：数据缺失。")
        if hld:
            lines.append(
                f"- **机构持仓（13F，滞后约 45 天）**：报告期末 {hld['quarter_end']}，已载入 {hld['count']} 家机构，首位机构 `{hld['top_holder']}`。"
            )
        elif it.get("holders_note"):
            lines.append(f"- **机构持仓（13F）**：{it['holders_note']}。")
        if it["errors"]:
            lines.append(f"- **缺失/降级说明**：{'；'.join(it['errors'])}")
        lines.append("")

    lines.extend(["## 三、美国宏观环境（FRED）", ""])
    if macro_series:
        lines.extend(
            [
                "| 指标 | 最新值 | 观测期 | 较上期变化 | 现实备注 |",
                "|---|---:|---|---:|---|",
            ]
        )
        for s in macro_series:
            last = s["values"][-1]
            diff = last - s["values"][-2]
            unit = s["unit"]
            val_txt = f"${last:,.2f} 万亿" if unit == "万亿美元" else f"{last:.2f}%"
            diff_txt = _signed(diff, " 万亿" if unit == "万亿美元" else " pct")
            note = (
                f"偏离 2.0% 通胀目标 {_signed(last - 2.0, ' pct')}"
                if s["key"] == "CPIAUCSL"
                else "官方历史观测值，存在发布滞后"
            )
            lines.append(f"| {s['title']} | {val_txt} | {s['dates'][-1]} | {diff_txt} | {note} |")
    else:
        lines.append("> 宏观数据暂不可用，未填估算值。")

    lines.extend(["", "## 四、自选股组合风险参考（skfolio 风险平价）", ""])
    if port_summary:
        lines.append(
            f"- 共同样本：{port_summary['start']} 至 {port_summary['end']}（{port_summary['samples']} 个交易日），"
            f"组合年化波动率 **{_fmt(port_summary['vol'], '%')}**（等权参考 {_fmt(port_summary.get('equalVol'), '%')}，"
            f"分散化系数 **{_fmt(port_summary.get('diversificationRatio'), '×')}**）。"
        )
        lines.extend(
            [
                "",
                "| 股票 | 模拟权重 | 个股年化波动率 | 风险贡献占比 |",
                "|---|---:|---:|---:|",
            ]
        )
        for sym, w, vol, rc in zip(
            port_summary["symbols"],
            port_summary["weights"],
            port_summary["individual"],
            port_summary["contribution"],
            strict=True,
        ):
            lines.append(f"| {sym} | {_fmt(w, '%')} | {_fmt(vol, '%')} | {_fmt(rc, '%')} |")
        lines.append("")
        lines.append("> 样本内数学模拟权重，仅供参考，非投资建议。")
    else:
        lines.append("> 可用共同行情标的不足 2 只或计算失败，跳过组合风险拆解。")

    dedup_warnings = list(dict.fromkeys(warnings))
    if dedup_warnings:
        lines.extend(["", "## 五、异常降级与风险提示", ""])
        for w in dedup_warnings:
            lines.append(f"- {w}")

    # Deduplicated SourceMeta table
    seen_src = set()
    uniq_sources = []
    for s in sources:
        k = (s["name"], s["label"], s["url"])
        if k not in seen_src:
            seen_src.add(k)
            uniq_sources.append(s)

    lines.extend(
        [
            "",
            "## 六、数据来源与时效标注（SourceMeta）",
            "",
            "| 数据项 | 来源 | 抓取时间 (UTC) | 状态 | 许可与说明 | 接口地址 |",
            "|---|---|---|---|---|---|",
        ]
    )
    for s in uniq_sources:
        state = "过期缓存" if s["stale"] else "有效"
        lines.append(
            f"| {s['label']} | {s['name']} | {s['at'][:19]} | {state} | {s['license']} | {s['url']} |"
        )

    rule_markdown = "\n".join(lines).strip() + "\n"

    # Optional D4 AI summary strictly over already-generated rule report
    if include_ai:
        ai_res = llm_summary.summarize(rule_markdown, cfg, transport=ai_transport)
    else:
        ai_res = llm_summary.SummaryResult(
            text=None, model=cfg.model, status="skipped", reason="已关闭 AI 摘要选项"
        )

    full_markdown = rule_markdown + "\n" + llm_summary.format_ai_section(ai_res)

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
