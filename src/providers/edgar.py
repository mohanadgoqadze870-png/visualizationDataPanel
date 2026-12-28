import json
import re

from defusedxml.ElementTree import fromstring

from src.providers.market import Market, result
from src.storage.cache import Unavailable
from src.storage.db import save_sec


def root_xml(body):
    root = fromstring(body)
    for tag in root.iter():
        tag.tag = tag.tag.split("}")[-1]
    return root


def form4_rows(body):
    root = root_xml(body)
    owners = root.findall(".//reportingOwnerId")
    return [
        {
            "日期": t.findtext("transactionDate/value"),
            "申报人": o.findtext("rptOwnerName"),
            "代码": t.findtext("transactionCoding/transactionCode"),
            "数量": t.findtext("transactionAmounts/transactionShares/value"),
            "价格": t.findtext("transactionAmounts/transactionPricePerShare/value"),
            "申报人 CIK": o.findtext("rptOwnerCik"),
        }
        for t in root.findall(".//nonDerivativeTransaction")
        for o in owners
    ]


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


def _to_float(val):
    try:
        return float(str(val).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def diff_13f(current_rows, previous_rows):
    """Compare two 13F holding snapshots by CUSIP (excluding put/call options)."""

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
                {"公司": row.get("公司") or cusip, "CUSIP": cusip, "股数": 0.0, "市值": 0.0},
            )
            entry["股数"] += _to_float(row.get("数量"))
            entry["市值"] += _to_float(row.get("申报市值（美元）"))
        return agg

    curr = aggregate(current_rows)
    prev = aggregate(previous_rows)
    changes = []
    for cusip in sorted(set(curr) | set(prev)):
        c = curr.get(cusip)
        p = prev.get(cusip)
        c_sh = c["股数"] if c else 0.0
        p_sh = p["股数"] if p else 0.0
        c_val = c["市值"] if c else 0.0
        p_val = p["市值"] if p else 0.0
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
                "本期市值": round(c_val, 2),
                "市值变动": round(c_val - p_val, 2),
            }
        )
    changes.sort(key=lambda r: abs(r["市值变动"]), reverse=True)
    return changes


def archive(cik, file):
    acc = file["accessionNumber"].replace("-", "")
    if not acc.isdigit() or not str(cik).isdigit():
        raise Unavailable("申报编号格式异常")
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/"


class Edgar(Market):
    def sec(self, url, ttl=3600):
        return self.get("SEC EDGAR", url, ttl, note="美国 SEC 公开申报，按披露日更新")

    def issuer(self):
        known = {"NVDA": "0001045810", "AAPL": "0000320193"}
        if self.symbol in known:
            return known[self.symbol]
        p = self.sec("https://www.sec.gov/files/company_tickers.json", 86400)
        for item in json.loads(p[0]).values():
            if item["ticker"] == self.symbol:
                return str(item["cik_str"]).zfill(10)
        raise Unavailable("未找到股票对应的 SEC CIK")

    def recent(self, cik, forms):
        p = self.sec(f"https://data.sec.gov/submissions/CIK{cik}.json")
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
        p, files = self.recent(cik, ["10-K", "10-Q", "8-K"])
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

    def form4(self):
        cik = self.issuer()
        index, files = self.recent(cik, ["4"])
        for f in files[:4]:
            doc = f["primaryDocument"].split("/")[-1]
            if not re.fullmatch(r"[\w.-]+\.xml", doc, re.IGNORECASE):
                continue
            p = self.sec(archive(cik, f) + doc, 86400 * 7)
            rows = form4_rows(p[0])
            if rows:
                save_sec(self.cfg.db, p[1], cik, f, rows)
                return result(
                    p,
                    rows,
                    "最近四份中首份含非衍生品交易的申报。P 买入，S 卖出，其他代码须核对原文。"
                    + (" 申报索引已过期" if index[1].stale else ""),
                )
        raise Unavailable("近期申报未解析到非衍生品交易")

    def _parse_13f_filing(self, cik, f):
        base = archive(cik, f)
        listing = self.sec(base + "index.json", 86400)
        for item in json.loads(listing[0])["directory"]["item"]:
            doc = item["name"]
            if (
                not re.fullmatch(r"[\w.-]+\.xml", doc, re.IGNORECASE)
                or doc == f["primaryDocument"].split("/")[-1]
            ):
                continue
            p = self.sec(base + doc, 86400 * 7)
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
