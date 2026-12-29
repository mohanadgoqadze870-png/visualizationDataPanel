import sqlite3
import pytest
from src.config import load
from src.storage.db import database, TABLES


def test_no_key(tmp_path, monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "ignored")
    assert not any(load(tmp_path).credentials.values())


def test_local_config(tmp_path):
    (tmp_path / ".env").write_text("FRED_API_KEY=example_secret\nSEC_RPS=4")
    cfg = load(tmp_path)
    assert cfg.credentials["FRED_API_KEY"] == "example_secret"
    assert "example_secret" not in repr(cfg) and cfg.sec_rps == 4


def test_rate_limit(tmp_path):
    (tmp_path / ".env").write_text("SEC_RPS=0\nFMP_DAILY_LIMIT=1.5")
    cfg = load(tmp_path)
    assert cfg.sec_rps == 5 and cfg.fmp_daily_limit == 250
    assert any("SEC_RPS" in w for w in cfg.warnings)
    assert any("FMP_DAILY_LIMIT" in w for w in cfg.warnings)


def test_schema(tmp_path):
    with database(load(tmp_path).db) as db:
        assert set(TABLES) == {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert db.execute("PRAGMA user_version").fetchone() == (1,)


def test_foreign_keys(tmp_path):
    with database(load(tmp_path).db) as db, pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO filings VALUES ('test','1','4','2026-01-01',NULL,42)")


def test_repeat_init(tmp_path):
    path = load(tmp_path).db
    with database(path) as db:
        db.execute("INSERT INTO sources VALUES (1,'fixture','2026-01-01','local','test',0)")
    with database(path) as db:
        assert db.execute("SELECT source FROM sources").fetchall() == [("fixture",)]
