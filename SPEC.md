# SPEC.md — trading-system 产品面规格

> 本文件是产品面真相文档（管线/数据/口径/边界），供 AI 会话快速上船与漂移检测。
> 席位/品种口径唯一权威源：`config/seat_universe.yaml`（README 与 AGENTS 从同源守门）。
> 日更操作历史与事故记录见 `docs/daily-data-update-handoff.md`。最后核对：2026-10-03。

## 1. 管线结构（[scripts/](scripts/)，脚本平铺，无构建）

- **数据采集**（Fiona 主源，多源回退）：
  `fetch_fiona_market_quotes.py`（行情：snapshot + dominant 序列，13 次/天）·
  `fetch_fiona_seat_rankings.py`（席位前 20 + 增减，9 次/天）·
  回退源：`fetch_akshare_seat_rankings.py`（郑商所延迟时）· `fetch_tdx_*.py` · `fetch_eastmoney_*.py` ·
  辅源：`fetch_ifind_option_factors.py` · `fetch_qhk_weather_risk.py`（天气，机构日报内部调用）。
- **报表生产**：`generate_institutional_seat_report.py`（机构合并专题）· `generate_margin_weighted_seat_report.py`（保证金金额口径，load_base_module 复用 futures_report 的 fetch_broker/add_sector_columns/filter_commodity_rows）· legacy：`generate_futures_report.py` / `generate_foreign_seat_report.py`（仅手动诊断，WRITE_REPORT_HTML=1 才出 HTML）。
- **工作站构建**：`build_research_dashboard.py`（消费日报 CSV + 行情 + 技术面 + 基本面 → output/research_dashboard/，快照 data/snapshots/*.json + run-manifest.json）。
- **口径加载**：`ts_config.py` ← `config/seat_universe.yaml`（所有名单禁硬编码）。
- **辅助**：`merge_seat_rows_fallback.py`（双源合并，合并产物排在单源之前）· `check_public_artifacts.py`（发布前校验）。

## 2. 数据结构与口径

- `config/seat_universe.yaml`：全量分组（内资 13/外资 3/家人 12，中信期货标记"亏损机构（特殊）"）、席位流子集（外 3/内 5，东吴期货仅子集）、品种排除分层（各链路语义不同：fiona 行情保留 SC/EC，席位链路排除——勿跨链路同步）、板块修正/分析板块/观察名单。
- `config/fundamental_sources.json`：63 品种基本面四层（supply/demand/cost/inventory）信源档案。
- `data/`：`fiona_main_quotes_YYYYMMDD.csv` · `fiona_main_position_rows_YYYYMMDD.csv` · `seat_flow_amount_YYYYMMDD.json` · `eastmoney_technical_snapshot_*.json` · `margin_reference.csv` 等。
- 输出：`output/research_dashboard/`（web 产物 + snapshots + manifest）、`output/institutional_seat_report_*/`、`output/margin_weighted_seat_report_*/`。
- 口径铁律：交易日/报告日全部 Asia/Shanghai；加多/减空=偏多；品种层面合并同席位所有合约；家人席位反向指标；看多红/看空绿。

## 3. 数据流

日更：`make daily`（fiona 行情→席位→技术面→基本面→两份日报→build→61 测试→公开产物校验）；
郑商所延迟：`make daily-merge`（akshare 补 + merge_seat_rows_fallback + fiona_plus_akshare 源跑日报）。
发布：同步私有开发仓 + 公开部署仓（futures-workstation，路径 ../futures-workstation-deploy2 本地检出）→ Pages 在线验证。报告日构建必须读同日 fiona 持仓 CSV，缺失/品种未覆盖即中止。

## 4. 环境变量与密钥

- `REPORT_DATE`（报告日覆盖）· `SEAT_ROWS_SOURCE`（fiona / fiona_plus_akshare / akshare / tdx）· `REFETCH_POSITIONS` · `REBUILD_SNAPSHOT=1`（修订已存在快照，默认拒绝覆盖）· `WRITE_REPORT_HTML=1`（legacy 日报 HTML）· `AKSEAT_CONTRACT_OVERRIDE`（换月期主力合约分歧显式覆盖）· `FIONA_MCP_URL`（默认公开免鉴权端点）。
- 无数据库、无后端服务；网络凭据仅 GitHub PAT（推送用）。

## 5. 已知边界（有意为之，勿当 bug 修）

- scripts 平铺不建 src 包为**渐进决策**：公共口径已收 ts_config；报表公共逻辑深度抽包需日更实跑验证后进行。
- 排名板整板未公布（全部行 0 持仓 + 非零变化）时证据 CSV 无行属预期，走 placeholder 放行；
  `SEAT_BOARD_UNPUBLISHED` 已于 2026-11-19 BZ 恢复后清空，**它不得与 quote_only 名单重叠**（重叠会重复计数）。
- SC/EC 无席位有行情（QUOTE_ONLY_VARIETIES），brokerRanking 留空不伪造。
- 快照默认拒绝覆盖：已有目标日快照只在显式 REBUILD_SNAPSHOT=1 时重建。
- tdx 链路排除 SC/EC/PD/PT 是 0921 首跑口径，是否纳入网站宇宙待用户确认。
