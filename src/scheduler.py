import argparse
import json
import logging
import os
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from src.analysis.report import generate_watchlist_report, list_reports
from src.config import ROOT, load
from src.providers.edgar import Edgar
from src.providers.market import Market
from src.storage.cache import Cache
from src.storage.db import atomic_write_text, database, quarantine_corrupt_file
from src.storage.watchlist import load_watchlist, load_watchlist_with_status

US_EASTERN = ZoneInfo("America/New_York")
LOG = logging.getLogger("vdp.scheduler")
_STATUS_WARNINGS: dict[Path, str] = {}

JOB_SPECS = [
    {
        "id": "market_update",
        "name": "行情/预期盘后更新",
        "schedule": "周一至周五 16:30 ET",
        "trigger": dict(day_of_week="mon-fri", hour=16, minute=30),
        "desc": "全自选股日线增量写入 Parquet 并刷新预期缓存",
    },
    {
        "id": "form4_update",
        "name": "Form 4 高管交易增量",
        "schedule": "周一至周五 17:00 ET",
        "trigger": dict(day_of_week="mon-fri", hour=17, minute=0),
        "desc": "抓取自选股最新内部人买卖申报并入库",
    },
    {
        "id": "sec13f_update",
        "name": "13F 季度持仓与变动检查",
        "schedule": "季报窗口期（1/2/4/5/7/8/10/11 月）每日 18:00 ET",
        "trigger": dict(month="1,2,4,5,7,8,10,11", hour=18, minute=0),
        "desc": "检查新披露 13F 并计算跨季度增减持 diff（滞后约 45 天）",
    },
    {
        "id": "earnings_calendar",
        "name": "每周财报日历提醒",
        "schedule": "每周一 08:30 ET",
        "trigger": dict(day_of_week="mon", hour=8, minute=30),
        "desc": "检查自选股近期 10-Q/10-K 披露与盈利预期更新",
    },
    {
        "id": "daily_report",
        "name": "每日中文研究报告生成",
        "schedule": "周一至周五 17:15 ET",
        "trigger": dict(day_of_week="mon-fri", hour=17, minute=15),
        "desc": "输出 reports/YYYY-MM-DD_watchlist.md（带来源标注与可选 AI 摘要）",
    },
]


def status_path(root=None) -> Path:
    return Path(ROOT if root is None else root) / "data" / "automation_status.json"


def load_status(root=None) -> dict:
    path = status_path(root)
    if not path.is_file():
        out = {"jobs": {}, "updated_at": None}
        if path in _STATUS_WARNINGS:
            out["warning"] = _STATUS_WARNINGS[path]
        return out
    try:
        data = json.loads(path.read_text(encoding="utf8"))
        if isinstance(data, dict) and isinstance(data.get("jobs", {}), dict):
            _STATUS_WARNINGS.pop(path, None)
            return data
        raise ValueError("JSON 结构异常")
    except Exception as exc:
        backup = quarantine_corrupt_file(path)
        bak_note = f"并已隔离备份至 {backup.name}" if backup else ""
        msg = f"自动化状态文件 automation_status.json 损坏（{type(exc).__name__}）{bak_note}，已重置任务记录"
        LOG.warning(msg)
        _STATUS_WARNINGS[path] = msg
        return {"jobs": {}, "updated_at": None, "warning": msg}


def _record_run(root, job_id, status, summary, warnings=(), extra=None):
    data = load_status(root)
    now = datetime.now(UTC).isoformat()
    entry = {
        "last_run": now,
        "status": status,
        "summary": summary,
        "warnings": list(warnings)[:10],
    }
    if extra:
        entry.update(extra)
    data.setdefault("jobs", {})[job_id] = entry
    data["updated_at"] = now
    data.pop("warning", None)
    path = status_path(root)
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))
    _STATUS_WARNINGS.pop(path, None)
    return entry


def _make_cache(cfg) -> Cache:
    return Cache(cfg.root / "data" / "cache.sqlite3")


def job_market_update(cfg=None, cache=None):
    cfg = cfg or load()
    cache = cache or _make_cache(cfg)
    symbols = load_watchlist(cfg.root)
    ok, warns = [], []
    with cache.force_refresh(True):
        for sym in symbols:
            m = Market(cfg, cache, sym)
            try:
                df, meta = m.prices()
                last_dt = str(df["日期"].max()) if not df.empty else "—"
                ok.append(f"{sym}({len(df)}日/截至{last_dt}/{meta.source})")
            except Exception as exc:
                warns.append(f"{sym} 行情失败：{exc}")
            try:
                m.forecasts()
            except Exception:
                pass
    st = "ok" if not warns else ("partial" if ok else "error")
    summary = f"已更新 {len(ok)}/{len(symbols)} 只自选股日线 Parquet" + (
        f"：{', '.join(ok)}" if ok else ""
    )
    return _record_run(cfg.root, "market_update", st, summary, warns)


def job_form4_update(cfg=None, cache=None):
    cfg = cfg or load()
    cache = cache or _make_cache(cfg)
    symbols = load_watchlist(cfg.root)
    has_sec = bool(cfg.credentials.get("SEC_USER_AGENT"))
    ok, warns = [], []
    for sym in symbols:
        ed = Edgar(cfg, cache, sym)
        try:
            if has_sec:
                df, _ = ed.form4()
                ok.append(f"{sym}(SEC:{len(df)}条)")
            else:
                df, _ = ed.insiders()
                ok.append(f"{sym}(Finviz:{len(df)}条)")
        except Exception as exc:
            warns.append(f"{sym} Form 4 失败：{exc}")
    st = "ok" if not warns else ("partial" if ok else "error")
    summary = f"已检查 {len(ok)}/{len(symbols)} 只自选股高管交易"
    return _record_run(cfg.root, "form4_update", st, summary, warns)


def job_sec13f_update(cfg=None, cache=None):
    cfg = cfg or load()
    cache = cache or _make_cache(cfg)
    symbols = load_watchlist(cfg.root)
    has_sec = bool(cfg.credentials.get("SEC_USER_AGENT"))
    ok, warns = [], []
    if has_sec:
        try:
            df, _ = Edgar(cfg, cache, symbols[0]).berkshire_diff()
            moved = df[df["变动类型"] != "不变"]
            ok.append(f"伯克希尔13F变动({len(moved)}项)")
        except Exception as exc:
            warns.append(f"伯克希尔 13F diff 失败：{exc}")
    for sym in symbols:
        try:
            df, _ = Market(cfg, cache, sym).holders()
            ok.append(f"{sym}({len(df)}家)")
        except Exception as exc:
            warns.append(f"{sym} 13F：{exc}")
    st = "ok" if ok and not warns else ("partial" if ok else "error")
    summary = (
        f"完成 13F 检查（{', '.join(ok)}）" if ok else "本次无可用 13F 更新"
    )
    return _record_run(cfg.root, "sec13f_update", st, summary, warns)


def job_earnings_calendar(cfg=None, cache=None):
    cfg = cfg or load()
    cache = cache or _make_cache(cfg)
    symbols = load_watchlist(cfg.root)
    has_sec = bool(cfg.credentials.get("SEC_USER_AGENT"))
    notes, warns = [], []
    for sym in symbols:
        ed = Edgar(cfg, cache, sym)
        if has_sec:
            try:
                df, _ = ed.filings()
                latest = df.iloc[0]
                notes.append(f"{sym} 最近 {latest['表单']} ({latest['披露日期']})")
                continue
            except Exception as exc:
                warns.append(f"{sym} SEC 申报查询失败：{exc}")
        try:
            df, _ = ed.forecasts()
            years = ", ".join(str(x) for x in df["预测财年"].tolist()[:2])
            notes.append(f"{sym} 预期财年 {years}")
        except Exception as exc:
            warns.append(f"{sym} 财报预期检查失败：{exc}")
    st = "ok" if notes and not warns else ("partial" if notes else "error")
    summary = "；".join(notes) if notes else "未获取到财报提醒"
    return _record_run(cfg.root, "earnings_calendar", st, summary, warns)


def job_daily_report(cfg=None, cache=None, *, include_ai=True):
    cfg = cfg or load()
    cache = cache or _make_cache(cfg)
    res = generate_watchlist_report(cache, cfg, include_ai=include_ai)
    all_failed = bool(res.symbols) and len(res.failed_symbols) == len(res.symbols)
    if all_failed:
        st = "error"
    elif res.warnings or res.ai_status == "degraded" or res.failed_symbols:
        st = "partial"
    else:
        st = "ok"
    warn_suffix = f"，含 {len(res.warnings)} 项异常/降级" if res.warnings else ""
    summary = (
        f"已生成 {res.path.name}（{len(res.symbols)} 只标的，"
        f"{len(res.sources)} 项来源标注，AI 状态：{res.ai_status}{warn_suffix}）"
    )
    return _record_run(
        cfg.root,
        "daily_report",
        st,
        summary,
        res.warnings,
        extra={
            "report": res.path.name,
            "ai_status": res.ai_status,
            "failed_symbols": list(res.failed_symbols),
        },
    )


def job_run_all(cfg=None, cache=None, *, include_ai=True):
    """Run all 5 research pipeline jobs in order so every status updates together before generating the report."""
    cfg = cfg or load()
    cache = cache or _make_cache(cfg)
    steps = {}
    for jid in ("market_update", "form4_update", "sec13f_update", "earnings_calendar"):
        steps[jid] = JOB_FUNCS[jid](cfg=cfg, cache=cache)
    rep = job_daily_report(cfg=cfg, cache=cache, include_ai=include_ai)
    steps["daily_report"] = rep
    ok_cnt = sum(1 for v in steps.values() if v.get("status") == "ok")
    partial_cnt = sum(1 for v in steps.values() if v.get("status") == "partial")
    err_cnt = sum(1 for v in steps.values() if v.get("status") == "error")
    if err_cnt == len(steps) or rep.get("status") == "error":
        overall = "error"
    elif partial_cnt or err_cnt:
        overall = "partial"
    else:
        overall = "ok"
    detail = f"全流程已更新 5/5 项任务（成功 {ok_cnt} / 部分降级 {partial_cnt} / 失败 {err_cnt}）· {rep['summary']}"
    return {
        "last_run": rep.get("last_run"),
        "status": overall,
        "summary": detail,
        "warnings": rep.get("warnings", []),
        "report": rep.get("report"),
        "ai_status": rep.get("ai_status"),
        "steps": {k: v.get("status") for k, v in steps.items()},
    }


JOB_FUNCS = {
    "market_update": job_market_update,
    "form4_update": job_form4_update,
    "sec13f_update": job_sec13f_update,
    "earnings_calendar": job_earnings_calendar,
    "daily_report": job_daily_report,
}


def _observed(d: date) -> date:
    if d.weekday() == 5:  # Saturday -> Friday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday -> Monday
        return d + timedelta(days=1)
    return d


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    last = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _good_friday(year: int) -> date:
    # Anonymous Gregorian algorithm for Easter Sunday minus 2 days
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month = (h + el - 7 * m + 114) // 31
    day = ((h + el - 7 * m + 114) % 31) + 1
    return date(year, month, day) - timedelta(days=2)


def us_market_holidays(year: int) -> set[date]:
    """Official NYSE/Nasdaq full-day market holidays for a given calendar year."""
    hols = {
        _observed(date(year, 1, 1)),            # New Year's Day
        _nth_weekday(year, 1, 0, 3),            # MLK Jr. Day (3rd Mon Jan)
        _nth_weekday(year, 2, 0, 3),            # Presidents' Day (3rd Mon Feb)
        _good_friday(year),                     # Good Friday
        _last_weekday(year, 5, 0),              # Memorial Day (last Mon May)
        _observed(date(year, 6, 19)),           # Juneteenth
        _observed(date(year, 7, 4)),            # Independence Day
        _nth_weekday(year, 9, 0, 1),            # Labor Day (1st Mon Sep)
        _nth_weekday(year, 11, 3, 4),           # Thanksgiving (4th Thu Nov)
        _observed(date(year, 12, 25)),          # Christmas Day
    }
    # If next year's Jan 1 falls on Saturday, NYSE observes it on Dec 31 of this year
    if date(year + 1, 1, 1).weekday() == 5:
        hols.add(date(year, 12, 31))
    return hols


def is_us_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in us_market_holidays(d.year)


def last_post_close_slot(now=None) -> datetime:
    """Return the most recent US trading-day 17:15 US/Eastern timestamp <= now."""
    cur = (now or datetime.now(UTC)).astimezone(US_EASTERN)
    candidate = cur.replace(hour=17, minute=15, second=0, microsecond=0)
    if cur < candidate:
        candidate -= timedelta(days=1)
    while not is_us_trading_day(candidate.date()):
        candidate -= timedelta(days=1)
    return candidate.astimezone(UTC)


def run_with_retry(
    job_id: str,
    cfg=None,
    cache=None,
    *,
    retries: int = 1,
    retry_delay: float = 15.0,
    skip_holiday: bool = False,
    **kwargs,
):
    """Execute a scheduler job and perform a delayed retry if it ends in total error."""
    if skip_holiday and job_id in ("market_update", "form4_update", "daily_report"):
        today_et = datetime.now(US_EASTERN).date()
        if not is_us_trading_day(today_et):
            resolved_cfg = cfg or load()
            return _record_run(
                resolved_cfg.root,
                job_id,
                "skipped",
                f"美股休市日（{today_et.isoformat()} 假日/周末），跳过盘后任务",
            )
    fn = JOB_FUNCS[job_id]
    entry = fn(cfg=cfg, cache=cache, **kwargs)
    attempt = 0
    while entry.get("status") == "error" and attempt < retries:
        attempt += 1
        LOG.warning("任务 %s 失败，%ss 后自动重试（第 %d/%d 次）", job_id, retry_delay, attempt, retries)
        if retry_delay > 0:
            time.sleep(retry_delay)
        if cache is not None:
            cache.errors.clear()
        entry = fn(cfg=cfg, cache=cache, **kwargs)
    return entry


def catch_up_missed_jobs(
    cfg=None,
    cache=None,
    *,
    include_ai=True,
    now=None,
    retry_delay: float = 15.0,
) -> list[str]:
    """Run missed or previously failed post-close update/report jobs once after sleep/restart."""
    resolved_cfg = cfg or load()
    cache = cache or _make_cache(resolved_cfg)
    ref_now = now or datetime.now(UTC)
    slot = last_post_close_slot(ref_now)
    state = load_status(resolved_cfg.root).get("jobs", {})
    ran = []

    def needs_run(job_id: str) -> bool:
        rec = state.get(job_id, {})
        raw = rec.get("last_run")
        if not raw:
            return True
        try:
            last_dt = datetime.fromisoformat(raw)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=UTC)
            if last_dt < slot:
                return True
            # Retry jobs stuck in total error after a 2-minute cooldown
            if rec.get("status") == "error" and (ref_now - last_dt).total_seconds() >= 120:
                return True
            return False
        except ValueError:
            return True

    if needs_run("market_update"):
        run_with_retry("market_update", resolved_cfg, cache, retries=1, retry_delay=retry_delay)
        ran.append("market_update")
    if needs_run("form4_update"):
        run_with_retry("form4_update", resolved_cfg, cache, retries=1, retry_delay=retry_delay)
        ran.append("form4_update")
    if needs_run("daily_report") or any(x in ran for x in ("market_update", "form4_update")):
        # Also re-generate today's report if upstream market/form4 just recovered from error
        if needs_run("daily_report") or state.get("daily_report", {}).get("status") == "error":
            run_with_retry(
                "daily_report",
                resolved_cfg,
                cache,
                retries=1,
                retry_delay=retry_delay,
                include_ai=include_ai,
            )
            ran.append("daily_report")
    return ran


def build_scheduler(cfg=None, *, background=False, include_ai=True):
    cls = BackgroundScheduler if background else BlockingScheduler
    sched = cls(timezone=US_EASTERN)
    for spec in JOB_SPECS:
        jid = spec["id"]
        # Keep cfg=None when omitted so every scheduled run reloads the latest .env
        kwargs = {"job_id": jid, "cfg": cfg, "retries": 1, "retry_delay": 30.0, "skip_holiday": True}
        if jid == "daily_report":
            kwargs["include_ai"] = include_ai
        sched.add_job(
            run_with_retry,
            trigger=CronTrigger(timezone=US_EASTERN, **spec["trigger"]),
            id=jid,
            name=spec["name"],
            kwargs=kwargs,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=43200,
        )
    return sched


def automation_snapshot(root=None, scheduler=None):
    base = ROOT if root is None else Path(root)
    state = load_status(base)
    wl, wl_warn = load_watchlist_with_status(base)
    snap_warnings = [w for w in (state.get("warning"), wl_warn) if w]
    sched_running = bool(scheduler is not None and getattr(scheduler, "running", False))
    jobs = []
    for spec in JOB_SPECS:
        rec = state.get("jobs", {}).get(spec["id"], {})
        next_run = None
        if scheduler is not None:
            try:
                job_obj = scheduler.get_job(spec["id"])
                if job_obj is not None and getattr(job_obj, "next_run_time", None):
                    next_run = job_obj.next_run_time.isoformat()
            except Exception:
                next_run = None
        jobs.append(
            {
                "id": spec["id"],
                "name": spec["name"],
                "schedule": spec["schedule"],
                "desc": spec["desc"],
                "last_run": rec.get("last_run"),
                "next_run": next_run,
                "status": rec.get("status", "idle"),
                "summary": rec.get("summary", "尚未运行"),
                "warnings": rec.get("warnings", []),
            }
        )
    out = {
        "timezone": "America/New_York (美东时间)",
        "scheduler_active": sched_running,
        "watchlist": wl,
        "jobs": jobs,
        "reports": list_reports(base)[:14],
        "updated_at": state.get("updated_at"),
    }
    if snap_warnings:
        out["warnings"] = snap_warnings
        out["warning"] = " · ".join(snap_warnings)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description="美股投研终端 P4 自动化调度器")
    parser.add_argument("--list", action="store_true", help="查看所有定时任务配置与最近状态")
    parser.add_argument("--run-now", action="store_true", help="立即执行一次盘后全流程（行情+Form4+日报）")
    parser.add_argument("--job", choices=list(JOB_FUNCS), help="立即执行单个指定任务")
    parser.add_argument("--no-ai", action="store_true", help="生成日报时不调用 Ollama AI 摘要")
    args = parser.parse_args(argv)

    os.environ.setdefault("MPLCONFIGDIR", str(ROOT / "data/mpl"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    cfg = load()
    with database(cfg.db):
        pass

    if args.list:
        snap = automation_snapshot(cfg.root)
        print(f"自选股：{', '.join(snap['watchlist'])} | 时区：{snap['timezone']}")
        for j in snap["jobs"]:
            print(f"- [{j['id']}] {j['name']} | {j['schedule']} | 状态={j['status']} | {j['summary']}")
        return 0

    include_ai = not args.no_ai
    cache = _make_cache(cfg)

    if args.job:
        fn = JOB_FUNCS[args.job]
        kwargs = {"cfg": cfg, "cache": cache}
        if args.job == "daily_report":
            kwargs["include_ai"] = include_ai
        entry = fn(**kwargs)
        print(json.dumps(entry, ensure_ascii=False, indent=2))
        return 0

    if args.run_now:
        print("▶ 执行全流程更新（行情 + Form 4 + 13F + 财报日历 + 今日日报）...", flush=True)
        res_all = job_run_all(cfg, cache, include_ai=include_ai)
        print("  ", res_all["summary"], flush=True)
        return 0

    sched = build_scheduler(cfg, background=False, include_ai=include_ai)
    print("P4 美股投研自动化调度器已启动（美东时间 America/New_York，按 Ctrl+C 停止）", flush=True)
    for spec in JOB_SPECS:
        print(f"  · {spec['name']}: {spec['schedule']}", flush=True)
    try:
        sched.start()
    except (KeyboardInterrupt, SystemExit):
        print("\n调度器已安全停止。", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
