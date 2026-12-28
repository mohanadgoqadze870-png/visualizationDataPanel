# AI 美股投研终端（visualizationDataPanel）

本地运行、纯研究用途的个人美股投研终端（已完成 **P0–P5** 全阶段交付）。仅监听本机 `127.0.0.1:8766`，不连接任何券商或实盘交易账户，所有分析均强制标注数据来源、抓取时间与计算依据，缺失项显示为 `—`，严禁编造数据。

---

## 核心功能与五页工作台

访问 `http://127.0.0.1:8766/` 为极简入口（**输入股票代码 + 填写数据源密钥**），确认代码或保存密钥后弹出 **五页选择目录**（支持快捷键 `1–5`）；进入 `/analysis` 后顶部吸顶导航栏可随时一键切换全部五页，并内置「密钥配置」与「日报与定时」弹窗：

| 页面 | 路径 | 核心能力与现实可读性设计 |
|---|---|---|
| **01 个股研究** | `/analysis#research` | 日线行情走势 + 年度财报摘要 + 分析师一致预期 + 简化 DCF（含 5×5 增速×折现率敏感性矩阵、终值占比预警）+ Finviz 同业横评 |
| **02 机构与高管** | `/analysis#institutional` | 13F 机构季度持仓（支持动态 CUSIP 解析，强制标注报告期末与约 45 天披露滞后，提供伯克希尔 13F 跨季变动 diff）+ Form 4 高管交易监控（排除拟售公告，附 SEC 原始链接与 10b5-1 减持提示） |
| **03 情绪与宏观** | `/analysis#sentiment-macro` | ProsusAI FinBERT（本机 ONNX 量化版）英文新闻标题情绪（含净情绪、极小样本预警与本地已有中文机译参考）+ FRED 美国宏观四指标（利率、失业率、CPI 同比内置 2.0% 通胀目标虚线、名义 GDP） |
| **04 策略回测** | `/analysis#backtest` | `bt` 均线择时回测（3/10、5/15、10/20），支持单边交易成本（0%–0.25%）与成本敏感性表、调仓信号明细、买入持有对比、短样本与低在市率夏普失真提示 |
| **05 组合风险** | `/analysis#portfolio` | `skfolio` 风险平价（ERC）/ 层次风险平价（HRP）/ 等权对比，相关性热力图、分散化系数、最高相关性预警、风险/权重拆解条；自动剔除交易日不足 21 天的异常/次新股并给出警告 |

### P4 自动化与每日研究报告
- **持久化自选股**：保存于 `data/watchlist.json`，网页端增删自选股自动与后台调度器同步。
- **每日中文研究报告**：自动汇总自选股行情、估值、情绪、高管异动、13F、美国宏观与组合风险，附完整 `SourceMeta` 来源表，输出至 `reports/YYYY-MM-DD_watchlist.md`。
- **可选 AI 解读（决策 D4）**：基于 Ollama Cloud `glm-5.3-flash`（OpenAI 兼容接口），仅把**已生成的规则报告与来源标注**作为上下文提炼摘要，固定标注「AI 生成，仅供参考」；未配置 `OLLAMA_API_KEY` 或接口超时时自动静默降级为纯规则报告。
- **定时任务（APScheduler · 美东时间 `America/New_York`）**：
  - 工作日 16:30 ET：`market_update`（自选股日线增量写入 Parquet）
  - 工作日 17:00 ET：`form4_update`（Form 4 高管交易增量）
  - 工作日 17:15 ET：`daily_report`（生成 `reports/YYYY-MM-DD_watchlist.md`）
  - 季报窗口期（1/2/4/5/7/8/10/11 月）每日 18:00 ET：`sec13f_update`（13F 季度持仓与变动检查）
  - 每周一 08:30 ET：`earnings_calendar`（近期财报与 10-Q/10-K 披露提醒）

---

## 快速启动

### 1. 环境准备
```sh
uv venv --python 3.12
uv pip sync requirements.txt
cp .env.example .env   # 按需填写 API Key（公开数据与回测免 Key 可直接使用）
```
> 注：仓库不含大体积模型权重，启动本地服务后会在后台自动预下载 `FinBERT` 情绪模型权重（`models/finbert/model.onnx`，约 106 MB，优先走魔搭 ModelScope 国内源并在网页顶部展示实时下载进度，下载期间不阻塞其余页面使用）；AI 解读模型 `glm-5.3-flash` 由用户在 `.env` 或网页「密钥配置」中自行配置 OpenAI 兼容 API Key。

### 2. 启动本地 Web 工作台（默认附带后台定时调度）
双击 `启动P2.command`（或 `启动P1.command`），或在终端运行：
```sh
.venv/bin/python p1.py
# 访问 http://127.0.0.1:8766/ 或 http://127.0.0.1:8766/analysis
```

### 3. 运行 P4 自动化与日报生成
双击 `启动P4自动化.command`，或在终端运行：
```sh
# 查看定时任务配置与最近运行状态
.venv/bin/python -m src.scheduler --list

# 立即执行一次盘后全流程（行情 + Form 4 + 今日研究报告）
.venv/bin/python -m src.scheduler --run-now

# 仅生成今日报告（可加 --no-ai 跳过 AI 解读）
.venv/bin/python -m src.scheduler --job daily_report

# 常驻前台运行调度器
.venv/bin/python -m src.scheduler
```

---

## 密钥与环境变量（`.env`）

所有公开数据（行情、财务、估值、同业、新闻情绪、13F 汇总、FRED 公开 CSV）**免 Key 即可使用**。按需在网页「密钥配置」或项目根目录 `.env`（模板见 `.env.example`，权限 `0600`，不入 Git）中填写：

| 变量名 | 用途 | 费用/说明 |
|---|---|---|
| `SEC_USER_AGENT` | SEC EDGAR 官方申报（10-K/10-Q/8-K/Form 4/伯克希尔 13F） | 免费免 Key，填写英文名 + 空格 + 真实邮箱 |
| `FMP_API_KEY` | FMP 年度利润表扩展接口 | 免费层约 250 次/天（本地支持 `FMP_DAILY_LIMIT` 限额） |
| `FRED_API_KEY` | FRED API 宏观序列 | 免费申请 |
| `OLLAMA_API_KEY` | Ollama Cloud AI 解读摘要（`OLLAMA_BASE_URL` / `OLLAMA_MODEL=glm-5.3-flash`） | 按用量计费，留空自动静默降级 |
| `SEC_RPS` | SEC 请求限速（1–10 req/s，默认 `5`） | 遵守 SEC 公平使用规则 |

---

## 风险与已知限制（合规声明）

1. **13F 披露滞后**：SEC 13F 机构持仓存在约 **45 天**披露延迟，且仅包含美股多头普通股（不含空头与期权对冲），所有机构视图与日报均标注数据截止季度，非实时持仓。
2. **非官方行情接口降级**：Yahoo Finance 属非官方接口，限流或中断时自动降级至 Stock Analysis 或本地过期缓存，并显式标出 `过期缓存` 与最后成功时间。
3. **公开页面解析风险**：Finviz / Stock Analysis / 13F.info 属公开网页解析，已启用本地缓存与节流退避，仅限个人研究使用。
4. **回测免责声明**：**历史回测收益不代表未来实盘收益**；当前免费日线窗口偏短，不含税费、融资利息与极端盘中冲击，低在市率下的年化夏普容易失真。
5. **情绪模型语言限制**：FinBERT 仅支持英文新闻标题字面语气分类，不阅读正文，也不预测短期涨跌；中文机译仅供参考。
6. **无实盘交易功能**：本终端仅用于研究、回测与模拟分析，**不连接任何实盘券商账户**，无任何下单能力。
7. **非投资建议**：本终端及所有自动生成报告（含可选 AI 解读段落）仅供个人研究参考，不构成任何投资建议或收益承诺。

---

## 测试与验收

```sh
# 运行全部离线单元测试（P0–P5：配置/数据库/SEC解析/分析引擎/P4调度报告/P5异常降级与安全契约）
.venv/bin/python -m pytest -q

# 运行联网公开源冒烟测试（需网络）
P1_LIVE=1 .venv/bin/python -m pytest -m smoke -q

# 前端脚本语法检查
node --check src/app/app.js && node --check src/app/analysis.js
```
