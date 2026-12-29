import difflib
import json
import re
import sqlite3
import time

import httpx

from src.config import ROOT

_REMOTE_CACHE: dict[str, tuple[float, list[dict]]] = {}
_VALID_SYM = re.compile(r"^[A-Z][A-Z0-9.-]{0,9}$")

# Curated US equity & ETF directory with Chinese names, English names, and common aliases
CATALOG = [
    ("NVDA", "英伟达", "NVIDIA Corporation", ["伟达", "显卡", "算力", "黄仁勋"]),
    ("AAPL", "苹果", "Apple Inc.", ["苹果公司", "iphone"]),
    ("MSFT", "微软", "Microsoft Corporation", ["微软公司", "openai"]),
    ("AMZN", "亚马逊", "Amazon.com Inc.", ["aws"]),
    ("GOOGL", "谷歌 A", "Alphabet Inc. Class A", ["谷歌", "alphabet", "google"]),
    ("GOOG", "谷歌 C", "Alphabet Inc. Class C", ["谷歌", "google"]),
    ("META", "Meta / 脸书", "Meta Platforms Inc.", ["脸书", "facebook", "扎克伯格"]),
    ("TSLA", "特斯拉", "Tesla Inc.", ["马斯克", "电车"]),
    ("SPCX", "SpaceX / 太空探索", "Space Exploration Technologies Corp.", ["spacex", "星链", "starlink", "马斯克", "航天"]),
    ("AVGO", "博通", "Broadcom Inc.", ["博通公司"]),
    ("TSM", "台积电", "Taiwan Semiconductor Manufacturing", ["tsmc", "台积"]),
    ("AMD", "超威半导体", "Advanced Micro Devices Inc.", ["超威", "苏姿丰"]),
    ("INTC", "英特尔", "Intel Corporation", ["牙膏厂"]),
    ("QCOM", "高通", "Qualcomm Incorporated", ["高通公司"]),
    ("MU", "美光科技", "Micron Technology Inc.", ["美光", "存储"]),
    ("ARM", "Arm 控股", "Arm Holdings plc", ["安谋"]),
    ("ASML", "阿斯麦", "ASML Holding N.V.", ["光刻机"]),
    ("MRVL", "迈威尔科技", "Marvell Technology Inc.", ["美满"]),
    ("SMCI", "超微电脑", "Super Micro Computer Inc.", ["超微"]),
    ("TXN", "德州仪器", "Texas Instruments Incorporated", ["德仪"]),
    ("AMAT", "应用材料", "Applied Materials Inc.", ["应材"]),
    ("LRCX", "泛林集团", "Lam Research Corporation", ["拉姆研究"]),
    ("KLAC", "科磊", "KLA Corporation", ["科天"]),
    ("SNPS", "新思科技", "Synopsys Inc.", ["eda"]),
    ("CDNS", "楷登电子", "Cadence Design Systems Inc.", ["eda"]),
    ("PLTR", "Palantir", "Palantir Technologies Inc.", ["帕兰提尔", "大数据"]),
    ("ORCL", "甲骨文", "Oracle Corporation", ["数据库"]),
    ("CRM", "赛富时", "Salesforce Inc.", ["salesforce"]),
    ("ADBE", "奥多比", "Adobe Inc.", ["ps", "创意软件"]),
    ("NOW", "ServiceNow", "ServiceNow Inc.", ["云服务"]),
    ("SNOW", "Snowflake", "Snowflake Inc.", ["雪花"]),
    ("PANW", "派拓网络", "Palo Alto Networks Inc.", ["网安"]),
    ("CRWD", "CrowdStrike", "CrowdStrike Holdings Inc.", ["网安"]),
    ("NFLX", "奈飞", "Netflix Inc.", ["网飞", "流媒体"]),
    ("DIS", "迪士尼", "The Walt Disney Company", ["迪斯尼"]),
    ("SPOT", "Spotify", "Spotify Technology S.A.", ["声田", "音乐"]),
    ("UBER", "优步", "Uber Technologies Inc.", ["打车"]),
    ("ABNB", "爱彼迎", "Airbnb Inc.", ["民宿"]),
    ("SHOP", "Shopify", "Shopify Inc.", ["独立站"]),
    ("APP", "AppLovin", "AppLovin Corporation", ["广告科技"]),
    ("NET", "Cloudflare", "Cloudflare Inc.", ["云安全", "cdn"]),
    ("DDOG", "Datadog", "Datadog Inc.", ["可观测性"]),
    ("MDB", "MongoDB", "MongoDB Inc.", ["数据库"]),
    ("IBM", "IBM", "International Business Machines", ["蓝色巨人"]),
    ("CSCO", "思科", "Cisco Systems Inc.", ["网络设备"]),
    ("DELL", "戴尔科技", "Dell Technologies Inc.", ["戴尔"]),
    ("HPQ", "惠普", "HP Inc.", ["惠普公司"]),
    ("ANET", "Arista 网络", "Arista Networks Inc.", ["交换机"]),
    ("VRT", "维谛技术", "Vertiv Holdings Co", ["液冷", "数据中心"]),
    ("CEG", "星座能源", "Constellation Energy Corp", ["核电"]),
    ("VST", "Vistra 能源", "Vistra Corp.", ["电力"]),
    ("BRK.B", "伯克希尔 B", "Berkshire Hathaway Inc. Class B", ["巴菲特", "伯克希尔"]),
    ("BRK.A", "伯克希尔 A", "Berkshire Hathaway Inc. Class A", ["巴菲特"]),
    ("JPM", "摩根大通", "JPMorgan Chase & Co.", ["小摩"]),
    ("BAC", "美国银行", "Bank of America Corporation", ["美银"]),
    ("WFC", "富国银行", "Wells Fargo & Company", ["富国"]),
    ("GS", "高盛", "The Goldman Sachs Group Inc.", ["高盛集团"]),
    ("MS", "摩根士丹利", "Morgan Stanley", ["大摩"]),
    ("C", "花旗集团", "Citigroup Inc.", ["花旗"]),
    ("V", "Visa / 维萨", "Visa Inc.", ["维萨", "信用卡"]),
    ("MA", "万事达", "Mastercard Incorporated", ["万事达卡"]),
    ("AXP", "美国运通", "American Express Company", ["运通"]),
    ("PYPL", "贝宝", "PayPal Holdings Inc.", ["支付"]),
    ("COIN", "Coinbase", "Coinbase Global Inc.", ["加密交易所"]),
    ("MSTR", "Strategy / 微策略", "Strategy Inc.", ["microstrategy", "微策略", "比特币"]),
    ("HOOD", "Robinhood", "Robinhood Markets Inc.", ["罗宾汉"]),
    ("BLK", "贝莱德", "BlackRock Inc.", ["资管"]),
    ("LLY", "礼来", "Eli Lilly and Company", ["减肥药", "医药"]),
    ("NVO", "诺和诺德", "Novo Nordisk A/S", ["减肥药", "司美格鲁肽"]),
    ("JNJ", "强生", "Johnson & Johnson", ["强生公司"]),
    ("UNH", "联合健康", "UnitedHealth Group Incorporated", ["医保"]),
    ("PFE", "辉瑞", "Pfizer Inc.", ["辉瑞制药"]),
    ("MRK", "默沙东", "Merck & Co. Inc.", ["默克"]),
    ("ABBV", "艾伯维", "AbbVie Inc.", ["生物制药"]),
    ("TMO", "赛默飞", "Thermo Fisher Scientific Inc.", ["生命科学"]),
    ("ISRG", "直觉外科", "Intuitive Surgical Inc.", ["手术机器人", "达芬奇"]),
    ("WMT", "沃尔玛", "Walmart Inc.", ["零售"]),
    ("COST", "好市多", "Costco Wholesale Corporation", ["开市客", "山姆竞品"]),
    ("HD", "家得宝", "The Home Depot Inc.", ["建材"]),
    ("MCD", "麦当劳", "McDonald's Corporation", ["金拱门"]),
    ("SBUX", "星巴克", "Starbucks Corporation", ["咖啡"]),
    ("KO", "可口可乐", "The Coca-Cola Company", ["可乐"]),
    ("PEP", "百事可乐", "PepsiCo Inc.", ["百事"]),
    ("PG", "宝洁", "The Procter & Gamble Company", ["日化"]),
    ("NKE", "耐克", "NIKE Inc.", ["运动"]),
    ("LULU", "露露乐蒙", "Lululemon Athletica Inc.", ["瑜伽"]),
    ("XOM", "埃克森美孚", "Exxon Mobil Corporation", ["石油", "美孚"]),
    ("CVX", "雪佛龙", "Chevron Corporation", ["石油"]),
    ("CAT", "卡特彼勒", "Caterpillar Inc.", ["工程机械"]),
    ("GE", "GE 航空航天", "GE Aerospace", ["通用电气"]),
    ("BA", "波音", "The Boeing Company", ["飞机"]),
    ("LMT", "洛克希德马丁", "Lockheed Martin Corporation", ["军工", "洛马"]),
    ("RTX", "雷神技术", "RTX Corporation", ["军工"]),
    ("RKLB", "Rocket Lab", "Rocket Lab USA Inc.", ["火箭实验室", "航天"]),
    ("IONQ", "IonQ 量子", "IonQ Inc.", ["量子计算"]),
    ("SOUN", "SoundHound AI", "SoundHound AI Inc.", ["语音ai"]),
    ("BABA", "阿里巴巴", "Alibaba Group Holding Limited", ["阿里", "淘宝"]),
    ("PDD", "拼多多", "PDD Holdings Inc.", ["拼多多", "temu"]),
    ("JD", "京东", "JD.com Inc.", ["京东集团"]),
    ("BIDU", "百度", "Baidu Inc.", ["百度公司"]),
    ("NIO", "蔚来", "NIO Inc.", ["蔚来汽车"]),
    ("XPEV", "小鹏汽车", "XPeng Inc.", ["小鹏"]),
    ("LI", "理想汽车", "Li Auto Inc.", ["理想"]),
    ("FUTU", "富途控股", "Futu Holdings Limited", ["富途"]),
    ("BILI", "哔哩哔哩", "Bilibili Inc.", ["b站", "小破站"]),
    ("TCEHY", "腾讯控股 ADR", "Tencent Holdings Ltd.", ["腾讯"]),
    ("SPY", "标普 500 ETF", "SPDR S&P 500 ETF Trust", ["标普500", "大盘"]),
    ("VOO", "先锋标普 500", "Vanguard S&P 500 ETF", ["标普500"]),
    ("QQQ", "纳指 100 ETF", "Invesco QQQ Trust", ["纳斯达克", "纳指"]),
    ("SOXX", "费城半导体 ETF", "iShares Semiconductor ETF", ["半导体"]),
    ("SMH", "VanEck 半导体 ETF", "VanEck Semiconductor ETF", ["半导体"]),
    ("IWM", "罗素 2000 ETF", "iShares Russell 2000 ETF", ["小盘股"]),
    ("TLT", "20年美债 ETF", "iShares 20+ Year Treasury Bond ETF", ["美债"]),
    ("GLD", "黄金 ETF", "SPDR Gold Shares", ["黄金"]),
]

_KNOWN_MAP = {sym: (zh, en, aliases) for sym, zh, en, aliases in CATALOG}


def _cached_sec_tickers(root=None):
    """Read already-cached SEC company_tickers.json from SQLite cache without network wait."""
    path = (ROOT if root is None else root) / "data" / "cache.sqlite3"
    if not path.is_file():
        return []
    try:
        with sqlite3.connect(path) as db:
            row = db.execute(
                "SELECT body FROM responses WHERE url LIKE '%company_tickers.json%' ORDER BY at DESC LIMIT 1"
            ).fetchone()
        if not row:
            return []
        raw = json.loads(row[0])
        out = []
        for item in raw.values():
            sym = str(item.get("ticker") or "").upper().strip()
            title = str(item.get("title") or "").strip()
            if sym and sym not in _KNOWN_MAP:
                out.append((sym, "", title, []))
        return out
    except Exception:
        return []


def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _remote_stockanalysis_search(q: str, limit: int = 6) -> list[dict]:
    """Query Stock Analysis public search API for uncommon/newly IPO'd US tickers."""
    key = q.lower()
    now = time.monotonic()
    cached = _REMOTE_CACHE.get(key)
    if cached and now - cached[0] < 3600:
        return cached[1][:limit]
    try:
        with httpx.Client(
            timeout=2.5,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
            },
        ) as client:
            r = client.get("https://stockanalysis.com/api/search", params={"q": q})
        if r.status_code != 200:
            return []
        items = r.json().get("data") or []
        out = []
        for it in items:
            if it.get("t") not in ("s", "e"):
                continue
            sym = str(it.get("s") or "").upper().strip()
            if not _VALID_SYM.fullmatch(sym):
                continue
            name = str(it.get("n") or "").strip()
            tag = "美股实时检索" if it.get("t") == "s" else "ETF 实时检索"
            out.append({"symbol": sym, "zh": "", "en": name, "reason": tag})
            if len(out) >= limit:
                break
        _REMOTE_CACHE[key] = (now, out)
        return out
    except Exception:
        return []


def search_symbols(query: str, *, limit: int = 8, root=None, allow_remote: bool = True) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return [
            {"symbol": s, "zh": zh, "en": en, "reason": "热门标的"}
            for s, zh, en, _ in CATALOG[:limit]
        ]

    ql = q.lower()
    qu = q.upper()
    scored = []

    def evaluate(entries):
        for sym, zh, en, aliases in entries:
            sym_l = sym.lower()
            zh_l = zh.lower()
            en_l = en.lower()
            score = 0.0
            reason = ""

            if sym == qu:
                score, reason = 100.0, "精确代码"
            elif sym.startswith(qu):
                score, reason = 94.0 - min(len(sym) - len(qu), 6), "代码前缀"
            elif zh and ql == zh_l:
                score, reason = 96.0, "中文名匹配"
            elif zh and ql in zh_l:
                score, reason = 90.0, "中文名匹配"
            elif any(ql == a.lower() for a in aliases):
                score, reason = 92.0, "常用简称"
            elif any(ql in a.lower() for a in aliases):
                score, reason = 86.0, "相关别名"
            elif ql in en_l:
                idx = en_l.find(ql)
                score, reason = (87.0 if idx == 0 else 82.0), "英文名匹配"
            elif len(ql) >= 2 and ql in sym_l:
                score, reason = 78.0, "代码包含"
            else:
                # Typo / fuzzy matching on ticker, Chinese name, and English words
                if ql.isascii() and len(ql) >= 2:
                    dist = _edit_distance(sym_l, ql)
                    ratio = difflib.SequenceMatcher(None, sym_l, ql).ratio()
                    if dist <= 1 and len(sym_l) >= 2:
                        score, reason = 76.0, "猜你想搜（拼写相近）"
                    elif dist == 2 and len(ql) >= 4 and ratio >= 0.55:
                        score, reason = 68.0, "猜你想搜（拼写相近）"
                    elif ratio >= 0.72:
                        score, reason = 64.0 + ratio * 10, "猜你想搜（拼写相近）"
                    else:
                        best_word = max(
                            (difflib.SequenceMatcher(None, w, ql).ratio() for w in en_l.split() if len(w) >= 3),
                            default=0.0,
                        )
                        if best_word >= 0.72:
                            score, reason = 60.0 + best_word * 15, "猜你想搜（英文相近）"
                elif zh:
                    ratio = difflib.SequenceMatcher(None, zh_l, ql).ratio()
                    if ratio >= 0.5:
                        score, reason = 65.0 + ratio * 15, "猜你想搜（中文相近）"

            if score > 0:
                scored.append((score, sym, zh, en, reason))

    evaluate(CATALOG)
    # Also scan cached SEC full-market universe if user searched something uncommon
    if len(scored) < limit or not any(s[0] >= 90 for s in scored):
        evaluate(_cached_sec_tickers(root))

    # Query live US equity directory BEFORE truncating to limit so real remote hits
    # outrank weak local fuzzy matches (score 60-75)
    if (
        allow_remote
        and len(q) >= 2
        and q.isascii()
        and not any(s[0] >= 90 for s in scored)
    ):
        for rank, item in enumerate(_remote_stockanalysis_search(q, limit=limit)):
            scored.append(
                (
                    85.0 - rank * 0.5,
                    item["symbol"],
                    item["zh"],
                    item["en"],
                    item["reason"],
                )
            )

    scored.sort(key=lambda x: (-x[0], len(x[1]), x[1]))
    seen = set()
    results = []
    for _, sym, zh, en, reason in scored:
        if sym in seen:
            continue
        seen.add(sym)
        results.append({"symbol": sym, "zh": zh, "en": en, "reason": reason})
        if len(results) >= limit:
            break
    return results
