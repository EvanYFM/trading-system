# 商品期货工作站日更任务书

> 派工：更新期货主站，报告日 YYYYMMDD（上海交易日）。按本卡核对席位、主力合约、覆盖率和快照；按本次授权交付候选产物或发布，返回回执。

源码从本仓根目录运行。发布目标为 `EvanYFM/futures-workstation` 根站。先读 [AGENTS.md](../../AGENTS.md)、[Makefile](../../Makefile) 和[异常记录](../daily-data-update-handoff.md)，以 [seat_universe.yaml](../../config/seat_universe.yaml) 确定当期品种及豁免。环境需要 Make 兼容的 shell、Python、Node、站点依赖及可访问的数据源；`DEPLOY_DIR` 指向公开仓的本地检出，用其既有索引核对历史。

## 执行与续跑

1. 同步源码和部署仓的 main，确认中国期货交易日。盘后取数，休市记录“无需更新”。检查当日快照是否存在；补录和重建要先区分，保留原版本。以下把 YYYYMMDD 和部署仓路径换为实值。
2. 常规整链在源码根运行 `make daily REPORT_DATE=YYYYMMDD DEPLOY_DIR="/path/to/futures-workstation"`。若处在交易所席位披露窗口，先依次运行 `make quotes REPORT_DATE=YYYYMMDD` 和 `make daily-wait REPORT_DATE=YYYYMMDD`。正常截止 19:00，北京时间，仅差一个发布单元可宽限至 20:00。退出 2 先补行情，退出 1 核对超时、报告日及缺失交易所。
3. 主源为 Fiona。只在符合交接手册的覆盖缺口时用 `make daily-merge`，传入相同报告日和部署目录，按报告日行情核对需覆盖的主力合约；保持补充品种白名单。该目标执行的步骤少于 daily，逐项核实 metals、ec、backtest 和 smoke 是否有本轮有效产物或检查；缺什么补对应 Make 目标，必要时重建受影响的候选快照。采集后中断，把同日行情、席位、合并源标记及已完成的 Make 目标记入回执。
   - **欧线观察（2026-12-25 新增，`make ec` 已并入 `daily` / `daily-merge` 及自动化常规 c 步，软失败不阻断主站）**：脚本 `scripts/fetch_ec_observation.py` 无密钥抓取航交所官网 SCFIS 当期精确值与 GCSP 准班率、Drewry 公开摘要、Fiona **逐合约**时序与最后交易日，把 SCFIS/SCFI 逐期沉淀在本地 `data/ec_index_history.csv`（被 gitignore，本机持续累积；原始原料写 `data/ec_observation.json`）。官网多期接口需登录，SCFIS 历史靠逐周沉淀，不要伪造缺失历史。
   - **SCFI（订舱先行，周五发布）周度刷新**：官网未登录只显示综合指数，分航线欧洲 USD/TEU 用 iFinD MCP `fetch_edb` 查「集装箱市场运价:上海港-欧洲基本港（单位美元/TEU）近 8 周」——**严禁**把查询误映射成的期货结算价、SCFIS 或综合指数写进 SCFI；核对 `indicator_description` 指标名无误后，把 `|日期|数值|` Markdown 行存为 `tmp/ifind_scfi_<date>.md`，在 `dashboard` 之前执行 `EC_SCFI_IFIND_FILE=tmp/ifind_scfi_<date>.md make ec REPORT_DATE=<date>`（或 `python scripts/fetch_ec_observation.py --ifind-scfi-file tmp/...`）。若 iFinD 不可用则跳过，页面显式标 SCFI 滞后天数且不触发先行背离信号。
   - **源端拼接坑（2026-12-25 实证）**：Fiona `get_futures_dominant_quotes` 在 EC 上会把 `dominant_id` 标签（如 EC2701）与另一合约的 close/prev_settlement 拼接（真实 EC2701 收 3769.5 却标成 EC2703 的 2422.5，已用 Neodata 交叉核实）。`fetch_fiona_market_quotes.py` 已加 `fix_mismatched_series_rows()`：快照非报告日走序列回填时用逐合约时序核验并同步修正 close/prev_settlement/OHLC/量仓；欧线板块本身一律用逐合约 `timeseries_quotes(contract=...)`，不用主力拼接序列。手录开舱/宣涨配置在 `config/ec_observation_manual.json`（可跟踪入库），规则引擎纯函数在 `scripts/ec_observation.py`，测试 `tests/test_ec_observation_20261225.py`。 **观察池过滤（2026-12-25 用户指定）**：距最后交易日 <10 个自然日、报告日成交额 <5,000 万元（Fiona `成交额` 字段，单位万元）、05/07/09/11 非传统主力月份一律剔除，进入 `excludedContracts` 附原因；成交额缺失不误剔但写 dataQuality。过滤后价差与风险只基于 `curve`（当前即 01/03/04，价差 01-03 与 03-04）。
4. 在 `output/research_dashboard/` 对账。夜盘补录检查行情底表和快照的来源日期，所有适用行与报告日一致；遇到跨日混合走手册的日线序列回退。按当前品种配置验覆盖，抽查精确合约的净多/净空前五。品种从缺席位恢复时，把代表性经纪商的持仓与当日机构报表 contract_rows 聚合对账，防止重复追加。
5. 对候选目录执行 `make test`、`make smoke`、`make artifacts DEPLOY_DIR="/path/to/futures-workstation"`（整链已执行且产物未改可复用结果）。smoke 输出 skip 时记“未验证”。检查 run-manifest 与 dashboard-meta 的最新日、日期集合和数量一致，既有历史仍可选。
6. 按 AGENTS.md 及公开仓数据提交白名单同步根站产物；保留 a-share/、us-market/ 及部署仓无关历史。上线核对[根站清单](https://evanyfm.github.io/futures-workstation/run-manifest.json)和[日期索引](https://evanyfm.github.io/futures-workstation/data/dashboard-meta.json)，进入目标交易日复核一个实际变化的品种。Make 构建结束只代表本地阶段完成。

## 交接回执

每阶段完结就把以下一行更新到本次任务的私有交接记录，附下一位执行者有权读取的产物链接。成功发布后可以直接引用公开版本。凭据、登录态和未经许可的原始数据留在获准环境。

```text
目标日期/截止时点＝　源码提交＝　阶段＝　输入与候选产物位置/版本＝
采集或回退缺项及观察期＝　验证（通过/失败/跳过）＝
发布（未要求/待授权/已推送/线上已核验）及提交＝　下一步命令或具体阻塞＝
```

同日接力先核对目标日期、代码版本及产物，再从首个未完成阶段继续。同一部署仓有并行提交时，在干净基线上准备变更，只暂存本站允许路径；远端前移后核对差异、重验并正常推送。已发布历史的修订单列原版本、差异及原因。发现新问题，在私有交接记录写下“来源和指标、影响日期、症状或样本、临时处置、恢复判据、修复或测试链接”；重复发生时引用原记录，公开仓只放适合公开的内容。

## output/ 目录的清理约束（2026-12-09 立规）

`output/` 下有三类目录同时承担**两个隐式职责**，不能按「产物」随意清空：

| 目录 | 职责一 | 职责二 | 只清内容的后果 |
| --- | --- | --- | --- |
| `institutional_seat_report_<日期>/` | `discover_dates` 靠**目录名**做日期索引 | `build_snapshot` 读其 `data/*.csv` 做席位输入 | 索引还在、输入变空 → 静默生成零席位快照 |
| `margin_weighted_seat_report_<日期>/` | 同上 | 同上 | 同上 |
| `research_dashboard/data/snapshots/` | 站点历史快照 | CTA / 趋势资金 / 金属比值的回看窗口 | 历史窗口变空；现在会从部署仓自动补回 |

要点：

1. **不要只清目录内容、保留目录名。** 索引由目录名承担，会掩盖输入缺失。
2. 需要某个日期退出构建，就把对应的 `*_seat_report_<日期>` **整个移走**，让 `discover_dates` 不再发现它。
3. 席位输入缺失时构建会以 `[FATAL]` 退出并给出 `make seats REPORT_DATE=<日期>`；这是预期行为，不要绕过。
4. 本地快照可整目录删除：构建会按 `PUBLIC_REPO_DIR` → 同级 `futures-workstation*` 的顺序
   找到部署仓并补回（2026-12-09 修复；此前默认路径写死 `../futures-workstation`，从未生效）。
5. `data/*main_position_rows_*.csv` 不在 git 内，是回填的唯一原始输入；清理时优先保留。
