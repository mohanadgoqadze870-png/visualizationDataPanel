import json
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urljoin
from uuid import uuid4
from zoneinfo import ZoneInfo

import pandas as pd
from bs4 import BeautifulSoup

from src.storage.cache import Unavailable


def parse_trade_date(raw, as_of=None):
    """Parse SEC YYYY-MM-DD or Finviz 'Dec 16 '26' / 'Oct 13' dates into a date object."""
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    ref = as_of or datetime.now(UTC).date()
    for fmt in ("%Y-%m-%d", "%b %d '%y", "%b %d, %Y", "%b %d %Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    try:
        d = datetime.strptime(f"{text} {ref.year}", "%b %d %Y").date()
        if d > ref + timedelta(days=1):
            d = d.replace(year=ref.year - 1)
        return d
    except ValueError:
        return None


def result(packet, rows, warning="", *, allow_empty=False, columns=None, extra_attrs=None):
    _, meta, state, error = packet
    if not rows and not allow_empty:
        raise Unavailable("来源未返回可识别的记录")
    df = pd.DataFrame(rows, columns=columns) if (not rows and columns) else pd.DataFrame(rows)
    df.attrs.update(state=state, warning=" · ".join(filter(None, [warning, error])))
    if extra_attrs:
        df.attrs.update(extra_attrs)
    return df, meta


def cells(table):
    return [
        [cell.get_text(" ", strip=True) for cell in row.select("th,td")]
        for row in table.select("tr")
    ]


def html(packet):
    return BeautifulSoup(packet[0].decode("utf8", "replace"), "html.parser")


class Market:
    def __init__(self, cfg, cache, symbol):
        self.cfg, self.cache, self.symbol = cfg, cache, symbol

    def get(self, *args, **kwargs):
        return self.cache.get(self.cfg, *args, **kwargs)

    def stock(self, page):
        try:
            return self.get(
                "Stock Analysis",
                f"https://stockanalysis.com/stocks/{self.symbol.lower()}/{page}/",
                3600 * 6,
                valid=lambda r: "<table" in r.text,
                note="公开页面，可能延迟，仅供研究",
            )
        except Unavailable as exc:
            if "HTTP 301" in str(exc) or "HTTP 302" in str(exc):
                return self.get(
                    "Stock Analysis",
                    f"https://stockanalysis.com/etf/{self.symbol.lower()}/{page}/",
                    3600 * 6,
                    valid=lambda r: "<table" in r.text,
                    note="公开页面（ETF），可能延迟，仅供研究",
                )
            raise

    def yahoo(self):
        y_sym = self.symbol.replace(".", "-")
        packet = self.get(
            "Yahoo Finance",
            f"https://query1.finance.yahoo.com/v8/finance/chart/{y_sym}",
            1800,
            params={"range": "3mo", "interval": "1d"},
            note="非官方接口，可能延迟",
            valid=lambda r: bool(r.json()["chart"]["result"][0]["timestamp"]),
        )
        data = json.loads(packet[0])["chart"]["result"][0]
        q = data["indicators"]["quote"][0]
        adj = data["indicators"].get("adjclose", [{}])[0].get("adjclose")
        rows = []
        for i, stamp in enumerate(data["timestamp"]):
            if q["close"][i] is None:
                continue
            rows.append(
                {
                    "日期": datetime.fromtimestamp(stamp, UTC).date().isoformat(),
                    "收盘": round(q["close"][i], 4),
                    "复权收盘": round(adj[i], 4) if adj and adj[i] != None else None,
                    "成交量": q["volume"][i],
                    "开盘": q["open"][i],
                    "最高": q["high"][i],
                    "最低": q["low"][i],
                }
            )
        return result(packet, rows[::-1])

    def _stock_prices(self, reason=""):
        packet = self.stock("history")
        rows = []
        table = cells(html(packet).select_one("table"))
        if table[0][:6] != ["Date", "Open", "High", "Low", "Close", "Adj. Close"]:
            raise Unavailable("历史行情表结构变化")
        for row in table[1:]:
            if len(row) != 8:
                continue
            try:
                date = datetime.strptime(row[0], "%b %d, %Y").date().isoformat()
                nums = [
                    float(v.replace(",", "")) if v not in ("-", "N/A") else None
                    for v in row[1:6]
                ]
                rows.append(
                    dict(
                        zip(
                            [
                                "日期",
                                "收盘",
                                "复权收盘",
                                "成交量",
                                "开盘",
                                "最高",
                                "最低",
                            ],
                            [
                                date,
                                nums[3],
                                nums[4],
                                int(row[7].replace(",", "")),
                                *nums[:3],
                            ],
                        )
                    )
                )
            except ValueError:
                continue
        clean_reason = (
            ""
            if not reason or "HTTP 404" in reason
            else (" · " + reason)
        )
        resolved_sym = self._detect_redirect_symbol(packet)
        extra = {}
        warn_parts = []
        if resolved_sym:
            extra["identity_changed"] = True
            extra["resolved_symbol"] = resolved_sym
            warn_parts.append(
                f"⚠ 标的身份变更提示：输入代码 {self.symbol} 已被数据源重定向至 {resolved_sym}（可能已更名、合并或代码复用），以下数据对应 {resolved_sym}，请核实身份"
            )
        warn_parts.append("Yahoo 暂不可用，使用备用日线" + clean_reason)
        return result(
            packet,
            rows,
            " · ".join(warn_parts),
            extra_attrs=extra,
        )

    def prices(self):
        yahoo_res = None
        yahoo_err = ""
        try:
            yahoo_res = self.yahoo()
        except (Unavailable, KeyError, TypeError, IndexError, ValueError) as e:
            yahoo_err = str(e) if isinstance(e, Unavailable) else ""

        if yahoo_res is not None and not yahoo_res[1].stale:
            df, meta = yahoo_res
        else:
            # Yahoo either failed outright or only returned an expired cached copy:
            # prefer fresh Stock Analysis prices over stale Yahoo cache.
            if yahoo_res is not None:
                yahoo_err = yahoo_res[0].attrs.get("warning", "") or "Yahoo 返回过期缓存"
            try:
                sa_df, sa_meta = self._stock_prices(yahoo_err)
                if (
                    yahoo_res is None
                    or not sa_meta.stale
                    or str(sa_df["日期"].max()) > str(yahoo_res[0]["日期"].max())
                ):
                    df, meta = sa_df, sa_meta
                else:
                    df, meta = yahoo_res
            except (Unavailable, KeyError, TypeError, IndexError, ValueError):
                if yahoo_res is not None:
                    df, meta = yahoo_res
                else:
                    raise
        folder = self.cfg.root / "data/parquet"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{self.symbol}.parquet"
        merged = df
        if target.is_file():
            try:
                old = pd.read_parquet(target)
                if "日期" in old.columns and not old.empty:
                    attrs = dict(df.attrs)
                    common_cols = [c for c in df.columns if c in old.columns]
                    # Guard against split/dividend retroactive adjclose jumps on overlapping dates
                    adj_consistent = True
                    if "复权收盘" in common_cols:
                        overlap = df[["日期", "复权收盘"]].merge(
                            old[["日期", "复权收盘"]], on="日期", suffixes=("_new", "_old")
                        ).dropna()
                        if not overlap.empty:
                            ratio = (
                                (overlap["复权收盘_new"] - overlap["复权收盘_old"]).abs()
                                / overlap["复权收盘_new"].abs().clip(lower=1e-9)
                            )
                            if (ratio > 0.005).any():
                                adj_consistent = False
                    if adj_consistent:
                        combined = pd.concat(
                            [df[common_cols], old[common_cols]], ignore_index=True
                        )
                        combined = combined.drop_duplicates(subset=["日期"], keep="first")
                        combined = combined.sort_values("日期", ascending=False).head(260).reset_index(drop=True)
                        combined.attrs.update(attrs)
                        merged = combined
            except Exception:
                merged = df
        tmp = folder / str(uuid4())
        merged.to_parquet(tmp, index=False)
        tmp.replace(target)

        # Flag delisted / long-halted tickers (>=14 days) or mild illiquid lag (behind last US close)
        notes = []
        if "/quote/otc/" in (meta.endpoint or "") and not merged.attrs.get("identity_changed"):
            notes.append("该代码已跳转至场外 OTC 报价，原美股可能已退市或更名")
        if "日期" in merged.columns and not merged.empty:
            last_str = str(merged["日期"].max())
            last_dt = parse_trade_date(last_str)
            if last_dt is not None:
                today_utc = datetime.now(UTC).date()
                lag_days = max(0, (today_utc - last_dt).days)
                if lag_days >= 14:
                    merged.attrs["delisted_or_halted"] = True
                    merged.attrs["price_lag_days"] = lag_days
                    merged.attrs["last_trade_date"] = last_str
                    notes.append(
                        f"⚠ 最新行情停留在 {last_str}（已停更 {lag_days} 天，疑似已退市、更名或长期停牌，切勿当作现价）"
                    )
                else:
                    try:
                        from src.scheduler import last_post_close_slot

                        expected_close = last_post_close_slot().astimezone(
                            ZoneInfo("America/New_York")
                        ).date()
                        if last_dt < expected_close:
                            merged.attrs["price_lag_days"] = (expected_close - last_dt).days
                            notes.append(
                                f"最新收盘停留在 {last_str}（落后最近美股交易日 {expected_close.isoformat()}，可能为低流动性/无成交日）"
                            )
                    except Exception:
                        pass
        if notes:
            merged.attrs["warning"] = " · ".join(
                filter(None, [*notes, merged.attrs.get("warning")])
            )
        return merged, meta

    def _preferred_base(self):
        m = re.match(r"^([A-Z]{1,5})(?:-P[A-Z]|\.PR\.[A-Z])$", self.symbol)
        return m.group(1) if m else None

    def _detect_redirect_symbol(self, packet):
        """Return uppercase ticker if Stock Analysis canonical/redirected URL resolves to another ticker."""
        urls = [packet[1].endpoint or ""]
        try:
            canon = html(packet).select_one('link[rel="canonical"][href]')
            if canon:
                urls.append(canon["href"])
        except Exception:
            pass
        norm_self = self.symbol.replace("-", ".").upper()
        for u in urls:
            m = re.search(r"/(?:stocks|etf|quote/[^/]+)/([^/]+)/", u, re.IGNORECASE)
            if m:
                resolved = m.group(1).upper()
                if resolved.replace("-", ".") != norm_self:
                    return resolved
        return None

    def _is_etf(self):
        try:
            self.get(
                "Stock Analysis",
                f"https://stockanalysis.com/etf/{self.symbol.lower()}/",
                86400,
                valid=lambda r: "<title" in r.text.lower(),
                note="公开页面（ETF），可能延迟，仅供研究",
                timeout=6.0,
            )
            return True
        except Unavailable:
            return False

    def financials(self):
        pref_base = self._preferred_base()
        for attempt in range(2):
            try:
                with self.cache.force_refresh(attempt > 0):
                    packet = self.stock("financials")
            except Unavailable as exc:
                if "HTTP 404" in str(exc):
                    if pref_base:
                        raise Unavailable(
                            f"{self.symbol} 为优先股，无独立上市公司年度财报（请查阅正股 {pref_base}）"
                        ) from None
                    if self._is_etf():
                        raise Unavailable(
                            f"{self.symbol} 为 ETF 基金，无传统上市公司年度财报（可查看行情、回测与组合风险）"
                        ) from None
                raise
            soup = html(packet)
            page_txt = soup.get_text(" ", strip=True)
            m_unit = re.search(
                r"in\s+(millions|thousands|billions)\s+([A-Z]{3})\b",
                page_txt,
                re.IGNORECASE,
            )
            if not m_unit:
                if packet[2] == "缓存" and attempt == 0:
                    self.cache.evict(packet[1].endpoint)
                    continue
                raise Unavailable("未确认报表币种和单位")
            break
        unit_en = m_unit.group(1).lower()
        currency = m_unit.group(2).upper()
        unit_zh = {"millions": "百万", "thousands": "千", "billions": "十亿"}[unit_en]
        cur_zh = "美元" if currency == "USD" else f" {currency}"
        rev_col = f"营收（{unit_zh}{cur_zh}）"
        ni_col = f"净利（{unit_zh}{cur_zh}）"
        eps_col = "EPS（美元）" if currency == "USD" else f"EPS（{currency}）"
        table = cells(soup.select_one("table"))
        rows = []
        for i, year in enumerate(table[0][1:], 1):
            if not year.startswith(("FY ", "TTM")):
                continue
            row = {"财年": year}
            for key, name in [
                ("Revenue", rev_col),
                ("Net Income", ni_col),
                ("Earnings Per Share", eps_col),
            ]:
                v = next(
                    (
                        t[i]
                        for t in table
                        if len(t) > i
                        and t[0]
                        in (key, key + " " + key + " Growth", key + " EPS Growth")
                    ),
                    None,
                )
                row[name] = v if v not in ("-", "Pro") else None
            if any(list(row.values())[1:]):
                rows.append(row)
        warns = []
        extra = {"currency": currency, "unit": unit_zh}
        if currency != "USD":
            warns.append(
                f"财报按 {currency}（{unit_zh}）披露，美股交易价按 USD 计价，跨币种对比需注意汇率。"
            )
        # Flag stale/delisted financials when latest fiscal year is >= 2 years old and no TTM exists
        has_ttm = any(str(r.get("财年", "")).startswith("TTM") for r in rows)
        fy_years = [
            int(m.group(1))
            for r in rows
            for m in [re.search(r"FY\s*(\d{4})", str(r.get("财年", "")))]
            if m
        ]
        if not has_ttm and fy_years:
            latest_fy = max(fy_years)
            if datetime.now(UTC).year - latest_fy >= 2:
                extra["stale_financials"] = True
                extra["latest_fiscal_year"] = latest_fy
                warns.append(
                    f"⚠ 最新财报停留在 FY {latest_fy}（已超 2 年未更新，标的可能已退市或停报）。"
                )
        return result(
            packet,
            rows,
            " · ".join(warns),
            extra_attrs=extra,
        )

    def forecasts(self):
        pref_base = self._preferred_base()
        try:
            packet = self.stock("forecast")
        except Unavailable as exc:
            if "HTTP 404" in str(exc):
                if pref_base:
                    raise Unavailable(
                        f"{self.symbol} 为优先股，无卖方分析师盈利预期（请查阅正股 {pref_base}）"
                    ) from None
                if self._is_etf():
                    raise Unavailable(
                        f"{self.symbol} 为 ETF 基金，无卖方分析师盈利预期（可查看行情、回测与组合风险）"
                    ) from None
            raise
        soup = html(packet)
        page_txt = soup.get_text(" ", strip=True)
        m_cur = re.search(r"Financial currency is\s+([A-Z]{3})\b", page_txt, re.I)
        currency = m_cur.group(1).upper() if m_cur else "USD"
        m_ana = re.search(r"According to\s+(\d+)\s+analysts?", page_txt, re.I)
        analysts = int(m_ana.group(1)) if m_ana else None
        rows = {}
        for t in soup.select("table"):
            grid = cells(t)
            if not grid or not grid[0] or grid[0][0] not in ("EPS", "Revenue"):
                continue
            metric = {"EPS": "平均 EPS", "Revenue": "平均营收"}[grid[0][0]]
            for r in grid[1:]:
                if not r or r[0] != "Avg":
                    continue
                for year, val in zip(grid[0][1:], r[1:]):
                    if val not in ("", "-", "Pro", "Upgrade") and re.search(r"\d", val):
                        rows.setdefault(year, {"预测财年": year})[metric] = val
        fetched_day = packet[1].fetched_at.date().isoformat()
        bits = [
            f"币种 {currency}",
            *( [f"覆盖 {analysts} 位分析师"] if analysts else [] ),
            f"抓取日 {fetched_day}",
        ]
        note = f"分析师一致预期（{' · '.join(bits)}），非实际业绩。B 表示十亿，M 表示百万。"
        return result(
            packet,
            list(rows.values()),
            note,
            extra_attrs={
                "currency": currency,
                "analysts": analysts,
                "updated_date": fetched_day,
            },
        )

    def finviz(self):
        # Finviz uses hyphens for share classes (e.g. BRK-B instead of BRK.B)
        fv_sym = self.symbol.replace(".", "-")
        return self.get(
            "Finviz",
            "https://finviz.com/stock",
            3600,
            params={"t": fv_sym},
            note="公开页面，仅供研究，非实时",
            valid=lambda r: "snapshot-table" in r.text,
        )

    def peers(self):
        packet = self.finviz()
        tag = html(packet).find("a", string="Peers")
        if not tag or "t=" not in tag["href"]:
            raise Unavailable("页面未提供同业列表")
        norm_self = self.symbol.replace("-", ".")
        return result(
            packet,
            [
                {"同业代码": v.replace("-", ".")}
                for v in tag["href"].split("t=")[1].split(",")
                if v and v.replace("-", ".") != norm_self
            ],
        )

    def _finviz_news(self):
        packet = self.finviz()
        fetched_et = packet[1].fetched_at.astimezone(ZoneInfo("America/New_York")).date()
        current_date = None
        rows = []
        for tr in html(packet).select("#news-table tr"):
            a = tr.select_one("a.tab-link-news")
            if not a:
                continue
            tds = tr.select("td")
            pub_time = None
            if tds:
                raw_ts = tds[0].get_text(" ", strip=True)
                parts = raw_ts.split()
                time_part = None
                if len(parts) == 2:
                    d_tok, time_part = parts
                    if d_tok.lower() == "today":
                        current_date = fetched_et.isoformat()
                    else:
                        try:
                            current_date = datetime.strptime(d_tok, "%b-%d-%y").date().isoformat()
                        except ValueError:
                            current_date = d_tok
                elif len(parts) == 1:
                    time_part = parts[0]
                if current_date and time_part:
                    try:
                        hhmm = datetime.strptime(time_part.upper(), "%I:%M%p").strftime("%H:%M")
                    except ValueError:
                        hhmm = time_part
                    pub_time = f"{current_date} {hhmm} ET"
                elif current_date:
                    pub_time = f"{current_date} ET"
            src_el = tr.select_one(".news-link-right span")
            outlet = src_el.get_text(" ", strip=True).strip("()") if src_el else None
            rows.append(
                {
                    "发布时间": pub_time,
                    "媒体": outlet or None,
                    "新闻标题": a.get_text(" ", strip=True),
                    "原文": urljoin(packet[1].endpoint, a["href"]),
                }
            )
            if len(rows) >= 30:
                break
        return result(packet, rows)

    def stockanalysis_news(self):
        try:
            packet = self.get(
                "Stock Analysis",
                f"https://stockanalysis.com/stocks/{self.symbol.lower()}/",
                3600,
                valid=lambda r: "<h3" in r.text,
                note="公开页面备用新闻，可能延迟，仅供研究",
                timeout=8.0,
            )
        except Unavailable as exc:
            if "HTTP 301" in str(exc) or "HTTP 302" in str(exc):
                packet = self.get(
                    "Stock Analysis",
                    f"https://stockanalysis.com/etf/{self.symbol.lower()}/",
                    3600,
                    valid=lambda r: "<h3" in r.text,
                    note="公开页面备用新闻（ETF），可能延迟，仅供研究",
                    timeout=8.0,
                )
            else:
                raise
        now_et = packet[1].fetched_at.astimezone(ZoneInfo("America/New_York"))
        rows = []
        seen = set()
        for h3 in html(packet).select("h3"):
            a = h3.find("a", href=True)
            if not a:
                continue
            title = a.get_text(" ", strip=True)
            href = urljoin(packet[1].endpoint, a["href"])
            if len(title) < 12 or title in seen or not href.startswith(("http://", "https://")):
                continue
            pub_time = None
            outlet = None
            box = h3.parent.parent if h3.parent and h3.parent.parent else h3.parent
            if box is not None:
                for node in box.select("div, span, time"):
                    txt = node.get_text(" ", strip=True)
                    if len(txt) > 70 or " - " not in txt:
                        continue
                    left, _, right = txt.partition(" - ")
                    m_rel = re.match(
                        r"^(\d+)\s+(minute|hour|day|week|month)s?\s+ago$",
                        left.strip(),
                        re.IGNORECASE,
                    )
                    if m_rel:
                        qty = int(m_rel.group(1))
                        unit = m_rel.group(2).lower()
                        if unit == "minute":
                            dt = now_et - timedelta(minutes=qty)
                            pub_time = dt.strftime("%Y-%m-%d %H:%M ET")
                        elif unit == "hour":
                            dt = now_et - timedelta(hours=qty)
                            pub_time = dt.strftime("%Y-%m-%d %H:%M ET")
                        elif unit == "day":
                            dt = now_et.date() - timedelta(days=qty)
                            pub_time = f"{dt.isoformat()} ET"
                        elif unit == "week":
                            dt = now_et.date() - timedelta(days=qty * 7)
                            pub_time = f"{dt.isoformat()} ET"
                        elif unit == "month":
                            dt = now_et.date() - timedelta(days=qty * 30)
                            pub_time = f"{dt.isoformat()} ET"
                        outlet = right.strip() or None
                        break
                    dt_abs = parse_trade_date(left.strip(), as_of=now_et.date())
                    if dt_abs is not None:
                        pub_time = f"{dt_abs.isoformat()} ET"
                        outlet = right.strip() or None
                        break
            if pub_time is None and outlet is None:
                continue
            seen.add(title)
            rows.append(
                {
                    "发布时间": pub_time,
                    "媒体": outlet,
                    "新闻标题": title,
                    "原文": href,
                }
            )
            if len(rows) >= 30:
                break
        return result(
            packet,
            rows,
            "Finviz 新闻暂不可用或滞后，已切换 Stock Analysis 备用英文新闻",
        )

    @staticmethod
    def _latest_news_date(df):
        best = None
        if "发布时间" not in df.columns:
            return None
        for val in df["发布时间"].dropna():
            m = re.match(r"^(\d{4}-\d{2}-\d{2})", str(val).strip())
            if m and (best is None or m.group(1) > best):
                best = m.group(1)
        return best

    def news(self):
        fv_res = None
        try:
            fv_res = self._finviz_news()
        except Unavailable:
            fv_res = None

        if fv_res is None:
            try:
                return self.stockanalysis_news()
            except Unavailable as exc:
                pref_base = self._preferred_base()
                if pref_base and "HTTP 404" in str(exc):
                    raise Unavailable(
                        f"{self.symbol} 为优先股，无独立新闻流（请查阅正股 {pref_base}）"
                    ) from None
                raise

        fv_df, fv_meta = fv_res
        fv_latest = self._latest_news_date(fv_df)
        now_et_date = fv_meta.fetched_at.astimezone(ZoneInfo("America/New_York")).date()
        is_stale_news = False
        if fv_latest:
            try:
                fv_dt = datetime.strptime(fv_latest, "%Y-%m-%d").date()
                is_stale_news = (now_et_date - fv_dt).days >= 7
            except ValueError:
                pass
        if is_stale_news:
            try:
                sa_df, sa_meta = self.stockanalysis_news()
                sa_latest = self._latest_news_date(sa_df)
                if sa_latest and (not fv_latest or sa_latest > fv_latest):
                    return sa_df, sa_meta
            except Unavailable:
                pass
        return fv_df, fv_meta

    def insiders(self, days=90, as_of=None):
        packet = self.finviz()
        ref = as_of or datetime.now(UTC).date()
        cutoff = ref - timedelta(days=days)
        rows = []
        seen = set()
        raw_count = 0
        excluded_old = 0
        for tr in html(packet).select("tr.fv-insider-row"):
            t = [x.get_text(" ", strip=True) for x in tr.select("td")]
            if len(t) < 9:
                continue
            a = tr.select_one('a[href*="sec.gov/Archives/"]')
            if not a or "xslF345" not in a["href"] or "Proposed" in t[3]:
                continue
            raw_count += 1
            dt = parse_trade_date(t[2], as_of=ref)
            if dt is None or dt < cutoff or dt > ref:
                excluded_old += 1
                continue
            iso_dt = dt.isoformat()
            href = a["href"].replace("http:", "https:")
            dedup_key = (iso_dt, t[0], t[3], t[5], t[4], href)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            rows.append(
                {
                    "日期": iso_dt,
                    "姓名": t[0],
                    "交易": t[3],
                    "股数": t[5],
                    "每股美元": t[4],
                    "身份": t[1],
                    "申报": href,
                }
            )
        rows.sort(key=lambda r: r["日期"], reverse=True)
        note = (
            f"近 {days} 天（{cutoff.isoformat()} 至 {ref.isoformat()}）Finviz Form 4 摘录（排除拟售公告"
            + (f"，已剔除 {excluded_old} 条超期记录" if excluded_old else "")
            + "；非全量，完整官方申报请配置 SEC 联系信息）。"
        )
        return result(
            packet,
            rows,
            note,
            allow_empty=True,
            columns=["日期", "姓名", "交易", "股数", "每股美元", "身份", "申报"],
            extra_attrs={
                "window_days": days,
                "window_start": cutoff.isoformat(),
                "window_end": ref.isoformat(),
                "coverage": "excerpt",
                "raw_count": raw_count,
                "excluded_old": excluded_old,
            },
        )

    def resolve_cusip(self):
        known = {"NVDA": "67066G104", "AAPL": "037833100"}
        if self.symbol in known:
            return known[self.symbol]
        packet = self.get(
            "13F.info",
            "https://13f.info/search",
            86400 * 7,
            params={"q": self.symbol},
            valid=lambda r: "13f.info" in r.text.lower() or "/cusip/" in r.text,
            note="公开检索页，用于解析普通股 CUSIP",
        )
        prefix = f"{self.symbol} - "
        for a in html(packet).select('a[href*="/cusip/"]'):
            href = (a.get("href") or "").strip()
            text = a.get_text(" ", strip=True)
            m = re.search(r"/cusip/([A-Za-z0-9]{9})$", href)
            if not m:
                continue
            if text.upper().startswith(prefix) and " - OPTION" not in text.upper():
                return m.group(1).upper()
        raise Unavailable(f"未在 13F.info 检索到 {self.symbol} 的普通股 CUSIP")

    def holders(self):
        cusip = self.resolve_cusip()
        d = datetime.now(UTC).date() - timedelta(days=46)
        q = (d.month - 1) // 3
        year = d.year if q else d.year - 1
        url = f"https://13f.info/data/cusip/{cusip}/{year}/{q or 4}"
        packet = self.get(
            "13F.info",
            url,
            86400,
            params={"options": "exclude"},
            valid=lambda r: bool(r.json()["data"]),
            note="按季度汇总，不含期权，披露约滞后 45 天",
        )
        rows = [
            {"报告期末": r[1][0], "机构": r[0][0], "股数": r[3], "市值（千美元）": r[2]}
            for r in json.loads(packet[0])["data"]
            if r[0][2] == cusip and r[4] is None
        ]
        return result(packet, rows[:50], "按来源顺序展示前 50 条，非当前持仓。")

    def fmp(self):
        packet = self.get(
            "FMP",
            "https://financialmodelingprep.com/stable/income-statement",
            86400,
            params={"symbol": self.symbol, "period": "annual", "limit": 5},
            key="FMP_API_KEY",
            valid=lambda r: (
                isinstance(r.json(), list) and bool(r.json()) and "date" in r.json()[0]
            ),
            note="按 FMP 账号权限使用",
        )
        rows = [
            {
                "期末": r["date"],
                "营收": r.get("revenue"),
                "净利润": r.get("netIncome"),
                "EPS": r.get("eps"),
                "币种": r.get("reportedCurrency"),
            }
            for r in json.loads(packet[0])
        ]
        from src.storage.db import save_financials

        save_financials(self.cfg.db, packet[1], self.symbol, rows)
        return result(packet, rows)

    def fred(self, series):
        title = {
            "CPIAUCSL": "美国 CPI 指数（季调）",
            "FEDFUNDS": "联邦基金有效利率（%）",
            "UNRATE": "失业率（%）",
            "GDP": "美国名义 GDP（十亿美元，季调年率）",
        }[series]
        packet = self.get(
            "FRED",
            "https://api.stlouisfed.org/fred/series/observations",
            21600,
            key="FRED_API_KEY",
            params={
                "series_id": series,
                "file_type": "json",
                "limit": 12,
                "sort_order": "desc",
            },
            valid=lambda r: bool(r.json()["observations"]),
            note="FRED，按原序列许可使用",
        )
        return result(
            packet,
            [
                {"观测期": r["date"], title: None if r["value"] == "." else r["value"]}
                for r in json.loads(packet[0])["observations"]
            ],
        )
