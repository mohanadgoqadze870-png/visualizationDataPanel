BEGIN;
CREATE TABLE IF NOT EXISTS sources (
 id INTEGER PRIMARY KEY, source TEXT NOT NULL, fetched_at TEXT NOT NULL,
 endpoint TEXT NOT NULL, license_note TEXT NOT NULL,
 stale INTEGER NOT NULL DEFAULT 0 CHECK(stale IN (0,1))
);
CREATE TABLE IF NOT EXISTS filings (
 accession TEXT PRIMARY KEY NOT NULL, cik TEXT NOT NULL, form TEXT NOT NULL,
 filed_at TEXT NOT NULL, period_end TEXT, source_id INTEGER NOT NULL REFERENCES sources(id)
);
CREATE INDEX IF NOT EXISTS idx_filing ON filings(cik,form,filed_at);
CREATE TABLE IF NOT EXISTS holdings_13f (
 accession TEXT NOT NULL REFERENCES filings(accession), line_no INTEGER NOT NULL,
 quarter_end TEXT NOT NULL, cusip TEXT NOT NULL, issuer TEXT NOT NULL,
 quantity TEXT, value_usd TEXT, put_call TEXT, PRIMARY KEY(accession,line_no)
);
CREATE TABLE IF NOT EXISTS form4_transactions (
 accession TEXT NOT NULL REFERENCES filings(accession), line_no INTEGER NOT NULL,
 owner_cik TEXT NOT NULL, traded_at TEXT NOT NULL, code TEXT NOT NULL,
 shares TEXT, price_usd TEXT, PRIMARY KEY(accession,line_no,owner_cik)
);
CREATE TABLE IF NOT EXISTS financial_snapshots (
 id INTEGER PRIMARY KEY, ticker TEXT NOT NULL, period_end TEXT NOT NULL,
 metric TEXT NOT NULL, value_decimal TEXT, unit TEXT NOT NULL,
 source_id INTEGER NOT NULL REFERENCES sources(id),
 UNIQUE(ticker,period_end,metric,unit,source_id)
);
PRAGMA user_version=1;
COMMIT;
