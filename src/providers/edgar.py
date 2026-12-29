import json
import re
from datetime import UTC, datetime, timedelta

from defusedxml.ElementTree import fromstring

from src.providers.market import Market, parse_trade_date, result
from src.storage.cache import Unavailable
from src.storage.db import save_sec

FORM4_CODE_LABELS = {
    "P": "Buy (P)",
    "S": "Sale (S)",
    "M": "Option Exercise (M)",
    "G": "Gift (G)",
    "A": "Award (A)",
    "F": "Tax Withholding (F)",
    "C": "Conversion (C)",
    "J": "Other (J)",
}


def root_xml(body):
    root = fromstring(body)
    for tag in root.iter():
        tag.tag = tag.tag.split("}")[-1]
    return root


def _owner_role(owner_node):
    rel = owner_node.find("reportingOwnerRelationship")
    if rel is None:
        return "—"
    title = (rel.findtext("officerTitle") or "").strip()
    if title:
        return title
    roles = []
    if (rel.findtext("isDirector") or "").strip().lower() in ("1", "true"):
        roles.append("Director")
    if (rel.findtext("isOfficer") or "").strip().lower() in ("1", "true"):
        roles.append("Officer")
    if (rel.findtext("isTenPercentOwner") or "").strip().lower() in ("1", "true"):
        roles.append("10% Owner")
    return " / ".join(roles) if roles else "—"


def form4_rows(body, filing_url=""):
    root = root_xml(body)
    owner_nodes = root.findall(".//reportingOwner")
    owners = []
    if owner_nodes:
        for node in owner_nodes:
            oid = node.find("reportingOwnerId")
            if oid is not None:
                owners.append((oid, _owner_role(node)))
    else:
        for oid in root.findall(".//reportingOwnerId"):
            owners.append((oid, "—"))
    rows = []
    for t in root.findall(".//nonDerivativeTransaction"):
        tx_date = (t.findtext("transactionDate/value") or "").strip() or None
        code = (t.findtext("transactionCoding/transactionCode") or "").strip().upper() or None
        shares = (t.findtext("transactionAmounts/transactionShares/value") or "").strip() or None
        price = (t.findtext("transactionAmounts/transactionPricePerShare/value") or "").strip() or None
        tx_label = FORM4_CODE_LABELS.get(code, code or "—")
        for o, role in owners:
            name = (o.findtext("rptOwnerName") or "").strip() or None
            cik = (o.findtext("rptOwnerCik") or "").strip() or None
            rows.append(
                {
                    "日期": tx_date,
                    "申报人": name,
                    "姓名": name or "—",
                    "身份": role,
                    "代码": code,
                    "交易": tx_label,
                    "数量": shares,
                    "股数": shares if shares is not None else "—",
                    "价格": price,
                    "每股美元": f"${price}" if price is not None else "—",
                    "申报人 CIK": cik,
                    "申报": filing_url or None,
                }
            )
    return rows


def holdings_rows(body):
    return [
        {
            "公司": r.findtext("nameOfIssuer"),
            "CUSIP": r.findtext("cusip"),
            "数量": r.findtext("shrsOrPrnAmt/sshPrnamt"),
            "单位": r.findtext("shrsOrPrnAmt/sshPrnamtType"),
            "申报市值（美元）": r.findtext("value"),
            "期权": r.findtext("putCall"),
        }
        for r in root_xml(body).iter("infoTable")
    ]


def _parse_num(val):
    if val is None:
        return None
    text = str(val).replace(",", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def diff_13f(current_rows, previous_rows):
    """Compare two 13F holding snapshots by CUSIP (excluding put/call options).

    Never treats missing/unparseable share counts as zero or '清仓'.
    """

    def aggregate(rows):
        agg = {}
        for row in rows:
            if row.get("期权"):
                continue
            cusip = (row.get("CUSIP") or "").strip().upper()
            if not cusip:
                continue
            entry = agg.setdefault(
                cusip,
                {
                    "公司": row.get("公司") or cusip,
                    "CUSIP": cusip,
                    "股数": 0.0,
                    "市值": 0.0,
                    "missing_shares": False,
                    "missing_value": False,
                },
            )
            sh = _parse_num(row.get("数量"))
            if sh is None:
                entry["missing_shares"] = True
            else:
                entry["股数"] += sh
            mv = _parse_num(row.get("申报市值（美元）"))
            if mv is None:
                entry["missing_value"] = True
            else:
                entry["市值"] += mv
        return agg

    curr = aggregate(current_rows)
    prev = aggregate(previous_rows)
    changes = []
    for cusip in sorted(set(curr) | set(prev)):
        c = curr.get(cusip)
        p = prev.get(cusip)
        c_missing = bool(c and c["missing_shares"])
        p_missing = bool(p and p["missing_shares"])
        c_val = None if (c and c["missing_value"]) else (c["市值"] if c else 0.0)
        p_val = None if (p and p["missing_value"]) else (p["市值"] if p else 0.0)
        val_delta = (
            round(c_val - p_val, 2)
            if (c_val is not None and p_val is not None)
            else None
        )

        if c_missing or p_missing:
            c_sh = None if (c is None or c_missing) else int(round(c["股数"]))
            p_sh = None if (p is None or p_missing) else int(round(p["股数"]))
            changes.append(
                {
                    "公司": (c or p)["公司"],
                    "CUSIP": cusip,
                    "变动类型": "数据缺失",
                    "本期股数": c_sh,
                    "上期股数": p_sh,
                    "股数变动": None,
                    "变动比例(%)": None,
                    "本期市值": round(c_val, 2) if c_val is not None else None,
                    "市值变动": val_delta,
                }
            )
            continue

        c_sh = c["股数"] if c else 0.0
        p_sh = p["股数"] if p else 0.0
        delta = c_sh - p_sh
        if p is None and c_sh > 0:
            action = "新进"
            pct_chg = None
        elif c is None or c_sh <= 0:
            action = "清仓"
            pct_chg = -100.0 if p_sh > 0 else None
        elif abs(delta) < 1e-6:
            action = "不变"
            pct_chg = 0.0
        else:
            action = "增持" if delta > 0 else "减持"
            pct_chg = round(delta / p_sh * 100, 2) if p_sh > 0 else None
        changes.append(
            {
                "公司": (c or p)["公司"],
                "CUSIP": cusip,
                "变动类型": action,
                "本期股数": int(round(c_sh)),
                "上期股数": int(round(p_sh)),
                "股数变动": int(round(delta)),
                "变动比例(%)": pct_chg,
                "本期市值": round(c_val, 2) if c_val is not None else None,
                "市值变动": val_delta,
            }
        )
    changes.sort(key=lambda r: abs(r["市值变动"]) if r["市值变动"] is not None else -1.0, reverse=True)
    return changes


def archive(cik, file):
    acc = file["accessionNumber"].replace("-", "")
    if not acc.isdigit() or not str(cik).isdigit():
        raise Unavailable("申报编号格式异常")
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/"


def _valid_company_tickers(r):
    data = r.json()
    return isinstance(data, dict) and bool(data) and all(
        isinstance(v, dict) and "ticker" in v and "cik_str" in v
        for v in list(data.values())[:3]
    )


def _valid_submissions(r):
    data = r.json()
    rec = data.get("filings", {}).get("recent") if isinstance(data, dict) else None
    return isinstance(rec, dict) and isinstance(rec.get("form"), list)


def _valid_index_json(r):
    data = r.json()
    items = data.get("directory", {}).get("item") if isinstance(data, dict) else None
    return isinstance(items, list)


def _valid_form4_xml(r):
    root = root_xml(r.content)
    return root is not None and root.tag.lower() == "ownershipdocument"


def _valid_13f_xml(r):
    root = root_xml(r.content)
    return root is not None and (
        root.tag.lower() == "informationtable" or root.find(".//infoTable") is not None
    )


class Edgar(Market):
    def sec(self, url, ttl=3600, *, valid=None):
        return self.get(
            "SEC EDGAR",
            url,
            ttl,
            note="美国 SEC 公开申报，按披露日更新",
            valid=valid,
        )

    def issuer(self):
        known = {"NVDA": "0001045810", "AAPL": "0000320193"}
        if self.symbol in known:
            return known[self.symbol]
        p = self.sec(
            "https://www.sec.gov/files/company_tickers.json",
            86400,
            valid=_valid_company_tickers,
        )
        for item in json.loads(p[0]).values():
            if item["ticker"] == self.symbol:
                return str(item["cik_str"]).zfill(10)
        raise Unavailable("未找到股票对应的 SEC CIK")

    def recent(self, cik, forms):
        p = self.sec(
            f"https://data.sec.gov/submissions/CIK{cik}.json",
            valid=_valid_submissions,
        )
        rec = json.loads(p[0])["filings"]["recent"]
        files = [
            {
                k: rec[k][i]
                for k in [
                    "form",
                    "primaryDocument",
                    "accessionNumber",
                    "filingDate",
                    "reportDate",
                ]
            }
            for i, f in enumerate(rec["form"])
            if f in forms
        ]
        if not files:
            raise Unavailable("近期申报中未找到该表单")
        return p, files

    def filings(self):
        cik = self.issuer()
        p, files = self.recent(cik, ["10-K", "10-Q", "8-K", "20-F", "6-K"])
        rows = []
        for f in files[:25]:
            save_sec(self.cfg.db, p[1], cik, f)
            rows.append(
                {
                    "披露日期": f["filingDate"],
                    "表单": f["form"],
                    "报告期": f["reportDate"],
                    "原文": archive(cik, f) + f["primaryDocument"],
                }
            )
        return result(p, rows)

    def form4(self, days=90, as_of=None, max_filings=25):
        cik = self.issuer()
        ref = as_of or datetime.now(UTC).date()
        cutoff = ref - timedelta(days=days)
        filing_cutoff = cutoff - timedelta(days=14)
        index, files = self.recent(cik, ["4"])

        candidates = []
        for f in files:
            f_dt = parse_trade_date(f.get("filingDate"), as_of=ref)
            if f_dt is not None and f_dt < filing_cutoff:
                continue
            if f_dt is not None and f_dt > ref + timedelta(days=1):
                continue
            candidates.append(f)

        truncated = len(candidates) > max_filings
        rows = []
        seen = set()
        checked = 0
        last_packet = index
        for f in candidates[:max_filings]:
            doc = f["primaryDocument"].split("/")[-1]
            if not re.fullmatch(r"[\w.-]+\.xml", doc, re.IGNORECASE):
                continue
            checked += 1
            base_url = archive(cik, f)
            # Individual filed Form 4 XMLs are immutable; keep cache active even during force-refresh
            # while the submissions index above was already refreshed.
            with self.cache.force_refresh(False):
                p = self.sec(base_url + doc, 86400 * 7, valid=_valid_form4_xml)
            last_packet = p
            parsed = form4_rows(p[0], filing_url=base_url + f["primaryDocument"])
            if parsed:
                save_sec(self.cfg.db, p[1], cik, f, parsed)
            for row in parsed:
                tx_dt = parse_trade_date(row.get("日期"), as_of=ref)
                if tx_dt is None or tx_dt < cutoff or tx_dt > ref:
                    continue
                row["日期"] = tx_dt.isoformat()
                dedup_key = (
                    row["日期"],
                    row.get("申报人 CIK") or row.get("申报人"),
                    row.get("代码"),
                    row.get("数量"),
                    row.get("价格"),
                    f["accessionNumber"],
                )
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                rows.append(row)

        rows.sort(key=lambda r: r["日期"], reverse=True)
        note = (
            f"SEC EDGAR 近 {days} 天（{cutoff.isoformat()} 至 {ref.isoformat()}）官方 Form 4"
            f"（核查 {checked} 份申报"
            + (f"，超出 {max_filings} 份上限已截断" if truncated else "")
            + "；P 买入，S 卖出，其他代码须核对原文）。"
            + (" 申报索引已过期" if index[1].stale else "")
        )
        return result(
            last_packet,
            rows,
            note,
            allow_empty=True,
            columns=[
                "日期",
                "申报人",
                "姓名",
                "身份",
                "代码",
                "交易",
                "数量",
                "股数",
                "价格",
                "每股美元",
                "申报人 CIK",
                "申报",
            ],
            extra_attrs={
                "window_days": days,
                "window_start": cutoff.isoformat(),
                "window_end": ref.isoformat(),
                "coverage": "sec_official",
                "filings_checked": checked,
                "truncated": truncated,
            },
        )

    def _parse_13f_filing(self, cik, f):
        base = archive(cik, f)
        listing = self.sec(base + "index.json", 86400, valid=_valid_index_json)
        for item in json.loads(listing[0])["directory"]["item"]:
            doc = item["name"]
            if (
                not re.fullmatch(r"[\w.-]+\.xml", doc, re.IGNORECASE)
                or doc == f["primaryDocument"].split("/")[-1]
            ):
                continue
            p = self.sec(base + doc, 86400 * 7, valid=_valid_13f_xml)
            rows = holdings_rows(p[0])
            if rows:
                save_sec(self.cfg.db, p[1], cik, f, rows)
                for row in rows:
                    row["报告期末"] = f["reportDate"]
                return p, rows
        raise Unavailable("未找到可解析的 13F 持仓明细")

    def berkshire(self):
        cik = "0001067983"
        index, files = self.recent(cik, ["13F-HR"])
        f = files[0]
        p, rows = self._parse_13f_filing(cik, f)
        return result(
            p,
            rows,
            "伯克希尔全组合，与上方个股选择无关。截止 "
            + f["reportDate"]
            + "，披露约滞后 45 天。"
            + (" 申报索引已过期" if index[1].stale else ""),
        )

    def berkshire_diff(self):
        cik = "0001067983"
        index, files = self.recent(cik, ["13F-HR"])
        if len(files) < 2:
            raise Unavailable("可用 13F 季度不足两期，无法对比持仓变动")
        p_curr, curr_rows = self._parse_13f_filing(cik, files[0])
        _, prev_rows = self._parse_13f_filing(cik, files[1])
        diff = diff_13f(curr_rows, prev_rows)
        for row in diff:
            row["本期截止"] = files[0]["reportDate"]
            row["上期截止"] = files[1]["reportDate"]
        return result(
            p_curr,
            diff,
            f"伯克希尔 13F 跨季变动：{files[1]['reportDate']} → {files[0]['reportDate']}（不含期权，披露滞后约 45 天）"
            + (" · 申报索引已过期" if index[1].stale else ""),
        )
