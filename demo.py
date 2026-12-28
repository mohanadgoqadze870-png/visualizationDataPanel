from datetime import datetime
from html import escape
import sqlite3
import subprocess
import sys
from src.config import load, ROOT
from src.storage.db import database, TABLES

cfg = load()
for directory in ("reports", "data/parquet"):
    (ROOT / directory).mkdir(parents=True, exist_ok=True)
result = subprocess.run([sys.executable,"-m","pytest","-q","--color=no"], cwd=ROOT,
                        capture_output=True, text=True)
print(result.stdout, result.stderr)
if result.returncode:
    sys.exit(result.returncode)
with database(cfg.db) as db:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
        sys.exit("数据库校验失败")
    rows = ""
    for table, label in TABLES.items():
        n = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        fields = " · ".join(r[1] for r in db.execute(f"PRAGMA table_info({table})"))
        rows += f"<details><summary><b>{n} 条</b>{label}</summary><code>{table}</code><p>{fields}</p></details>"
status = "".join(f'<li>{key}　{"已填写，未联网验证" if val else "未填写"}</li>' for key,val in cfg.credentials.items())
now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
page = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>P0 · 美股投研终端</title>
<style>
body{max-width:820px;margin:auto;padding:38px 20px;background:#f6f7f3;color:#183632;font:16px/1.65 system-ui}
header{display:flex;justify-content:space-between;align-items:center;color:#106554;font-weight:650}
h1{font-size:clamp(26px,5vw,38px);margin:25px 0 2px}h2{font-size:19px;margin-top:28px}
p,footer{color:#506760;font-size:14px}section{padding:20px;background:#124d43;color:white;border-radius:14px}
section strong{font-size:24px}aside{display:grid;grid-template-columns:1fr 1fr;gap:26px}
summary{cursor:pointer;padding:11px 0}details{border-bottom:1px solid #cddad4;overflow-wrap:anywhere}
b,code{color:#117762}b{float:right}ul{list-style:none;padding:0;font:14px/2.3 monospace}
footer{margin-top:34px;border-top:1px solid #cddad4;padding-top:16px}
@media(max-width:680px){aside{grid-template-columns:1fr;gap:0}section{font-size:14px}}
</style>"""
page += f"""<header>美股投研终端 <span>P0 / 本地自检</span></header>
<h1>项目骨架已就绪</h1><p>上次自检　{now}　·　重新运行启动脚本可更新结果</p>
<section><strong>✓ 离线测试通过</strong>　{escape(result.stdout.strip().splitlines()[-1])}<br>
Python {sys.version.split()[0]}　 /　SQLite {sqlite3.sqlite_version}　 /　数据库完整性检查通过</section>
<aside><div><h2>数据表 · 点击查看字段</h2>{rows}
<p>条数来自本地数据库。空表表示尚无记录，不代表财务指标为零。</p></div>
<div><h2>数据接口配置</h2><ul>{status}</ul>
<p>P0 无需密钥。这里只检查配置是否填写，不请求外部服务。</p>
<h2>本次验证范围</h2><p>配置读取与脱敏、限速参数、表结构、外键约束和重复初始化。测试数据仅写入临时目录。</p></div></aside>
<footer>当前阶段未接入个股数据、AI 解读或交易账户。仅供研究，不构成投资建议。</footer></html>"""
(ROOT / "P0.html").write_text(page, encoding="utf8")
print(cfg.db, "自检完成")
