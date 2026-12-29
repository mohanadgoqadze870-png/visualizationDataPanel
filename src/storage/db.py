import logging
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

LOG = logging.getLogger("vdp.storage")

TABLES = {
    "filings": "监管文件",
    "holdings_13f": "13F 机构持仓",
    "form4_transactions": "Form 4 高管交易",
    "financial_snapshots": "财务快照",
    "sources": "来源记录",
}


def quarantine_corrupt_file(path) -> Path | None:
    """Rename a corrupted local state file to <name>.corrupt.<timestamp> so it is never silently wiped."""
    target = Path(path)
    if not target.is_file():
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    dest = target.with_name(f"{target.name}.corrupt.{stamp}")
    i = 1
    while dest.exists():
        i += 1
        dest = target.with_name(f"{target.name}.corrupt.{stamp}_{i}")
    try:
        os.replace(target, dest)
        LOG.warning("检测到损坏文件，已隔离备份：%s -> %s", target, dest)
        return dest
    except OSError:
        return None


def atomic_write_text(path, text: str) -> None:
    """Concurrency-safe atomic write using a unique temporary file in the same directory."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as fp:
            fp.write(text)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise ValueError("不支持的数据库版本")
        if version == 0:
            conn.executescript(Path(__file__).with_name("schema.sql").read_text())
        with conn:
            yield conn
    finally:
        conn.close()


def source_id(db, meta):
    values = (
        meta.source,
        meta.fetched_at.isoformat(),
        meta.endpoint,
        meta.license_note,
    )
    old = db.execute(
        "SELECT id FROM sources WHERE source=? AND fetched_at=? AND endpoint=? AND license_note=?",
        values,
    ).fetchone()
    if old:
        return old[0]
    return db.execute(
        "INSERT INTO sources(source,fetched_at,endpoint,license_note,stale) VALUES (?,?,?,?,?)",
        (*values, meta.stale),
    ).lastrowid


def save_financials(path, meta, ticker, rows):
    with database(path) as db:
        sid = source_id(db, meta)
        for r in rows:
            if not r["币种"]:
                continue
            for k in ("营收", "净利润", "EPS"):
                unit = r["币种"] + ("/share" if k == "EPS" else "")
                db.execute(
                    """INSERT OR IGNORE INTO financial_snapshots
                    (ticker,period_end,metric,value_decimal,unit,source_id) VALUES(?,?,?,?,?,?)""",
                    (ticker, r["期末"], k, r[k], unit, sid),
                )


def save_sec(path, meta, cik, file, items=()):
    with database(path) as db:
        sid = source_id(db, meta)
        acc = file["accessionNumber"]
        db.execute(
            "INSERT OR IGNORE INTO filings VALUES(?,?,?,?,?,?)",
            (acc, cik, file["form"], file["filingDate"], file.get("reportDate"), sid),
        )
        for i, row in enumerate(items, 1):
            if file["form"] == "13F-HR":
                db.execute(
                    "INSERT OR IGNORE INTO holdings_13f VALUES (?,?,?,?,?,?,?,?)",
                    (
                        acc,
                        i,
                        file["reportDate"],
                        row["CUSIP"],
                        row["公司"],
                        row["数量"],
                        row["申报市值（美元）"],
                        row["期权"],
                    ),
                )
            elif file["form"] == "4":
                db.execute(
                    "INSERT OR IGNORE INTO form4_transactions VALUES (?,?,?,?,?,?,?)",
                    (
                        acc,
                        i,
                        row["申报人 CIK"],
                        row["日期"],
                        row["代码"],
                        row["数量"],
                        row["价格"],
                    ),
                )
