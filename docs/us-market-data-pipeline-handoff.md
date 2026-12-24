# 美股与美债仪表盘 · 数据获取全流程 Handoff

> **用途**：交付/协作/断点续跑的完整操作手册，对齐 `docs/ashare-data-pipeline-handoff.md` 体例。
> **线上**：https://evanyfm.github.io/futures-workstation/us-market/ （主站「美股美债」标签页，iframe 嵌入）
> **调度**：WorkBuddy 定时自动化，每周二至周六 **07:00 启动采集**（北京时间，美股交易日次日）。
> **交付时点**：管线耗时 7–12 分钟，**通常 07:05–07:15 提交、07:15 前后线上可读**。
> 巡检判「是否延迟」请以「07:00 是否准点启动 + 耗时是否在 7–12 分钟」为参照，
> 不要用「07:00 前是否已上线」——后者会恒定判失败（详见 §4f.22）。
> **首次上线**：2026-10-21（核心五模块 U1/U2/U2b/B1/B2/B3）
> **2026-10-23 改版**：**删除债务时钟**；新增「④ 美元流动性与风险偏好」（资金价格/净流动性/信用波动/风格轮动）；
> 收益率曲线加关键期限矩阵。快照契约同步：删 `debt`，增 `liquidity`。
> **2026-10-23 二次改版**：新增「⑤ 结构判别与观察池」——指数层 × 宽度层二分（结构性去AI / 全面避险 / 全面risk-on / 窄幅抱团），
> 加 AI链/非AI链等权差、z≥2 离散度、18 只观察池 ETF。快照增 `structure`。

---

## 1. 产出物与目录结构

```
已有网站优化/
├── trading-system-fresh/               # 私有源码仓（管线所在）
│   ├── scripts/fetch_us_market_daily.py   # 采集+计算+组装 一体脚本（唯一入口）
│   ├── scripts/apply_us_market_calls.py   # 每日研判校验合并（calls 字段）
│   └── scripts/vendor/xlrd/               # ACM .xls 解析（纯 Python，已固化）
└── futures-workstation-deploy2/        # 公开部署仓（= GitHub EvanYFM/futures-workstation）
    └── us-market/                         # 子站（自包含，与 a-share 同构）
        ├── index.html / app.js            # 前端渲染器
        ├── assets/echarts.min.js          # 与 a-share 同一份字节
        └── data/
            ├── dashboard-meta.json        # { generatedAt, dates[] }
            └── snapshots/YYYYMMDD.json    # 美东交易日快照
```

子站本体与数据均只在部署仓（同 a-share 先例）；源仓不复制子站，避免双源漂移。

## 2. 流程总览

| # | 步骤 | 命令 | 要点 |
|---|------|------|------|
| 1 | 采集计算 | `python scripts/fetch_us_market_daily.py` | 唯一脚本，内部 6 步：Yahoo 行情 → 指数/跨资产 → 板块 → 七巨头/AI → 美债 → 组装 |
| 2 | 幂等判断 | 脚本内自检 | 当日快照已存在 → 静默退出；`--force` 强制重建 |
| 2b | 历史日回放（可选） | `python scripts/fetch_us_market_daily.py --date YYYYMMDD` | 按指定美东交易日重建（2026-11-05 起）；非交易日自动回退到之前最近交易日；不可重建项见 §5 坑位 16 |
| 3 | **生成研判** | `python scripts/apply_us_market_calls.py --file tmp/calls_<date>.json --date <date>` | 由自动化 agent 在快照基础上写 3 条 cards + sig；脚本校验结构与数字密度后写入 `calls`（缺省留空会导致第⑧板块只显示占位） |
| 4 | 发布 | 自动化内完成 | 仅 `us-market/data/**` 入 `us-market:` 提交（**禁用 `data:` 前缀**）→ `git pull --rebase` → push |

手工发布等价命令见 §6。休市日：Yahoo 最新交易日 == 已有最新快照 → 幂等退出，无需人工干预。

## 3. 数据源矩阵

| 数据 | 源 | 认证 | 降级 |
|------|----|------|------|
| 指数/ETF/个股/VIX/DXY/黄金/原油/MOVE/观察池 ETF | Yahoo v8 chart API | 无需 | 单 symbol 失败该字段显示「—」（逐 symbol 隔离，不拖垮全量）；当日 `close` 为空时按 §5 坑位 20 用 `meta.regularMarketPrice` 回填（仅常规时段收盘后） |
| 美债全期限名义/实际收益率 | home.treasury.gov 日度 CSV（2025+2026 两年） | 无需 | 该年获取失败 → notes 标注，曲线/三因子显示「—」 |
| 期限溢价 ACMTP10 | NY Fed ACMTermPremium.xls（日度表，10MB，xlrd 解析） | 无需 | 失败 → 三因子中该项「—」 |
| 资金价格：SOFR / EFFR / IORB | FRED `SOFR` / `EFFR` / `IORB` | `macro-workstation/config/fred_api_key.txt` | 失败 → 资金价格卡「—」并写 notes |
| 流动性数量：WALCL / WTREGEN（TGA）/ RRPONTSYD / WRESBAL | FRED（周频/日频） | 同上 | 失败 → 净流动性图隐藏并写 notes |
| 信用：高收益债利差 | FRED `BAMLH0A0HYM2` | 同上 | 失败 → 「—」 |
| 波动：VIX / VIX3M / MOVE | Yahoo `^VIX` `^MOVE`；FRED `VXVCLS` | 同上 | 失败 → 「—」 |
| 尾部风险：SKEW / VVIX | CBOE 全史 CSV（`cdn.cboe.com/.../SKEW_History.csv`、`VVIX_History.csv`，307 跳转，urllib 自动跟随） | 无需 | 失败 → 「—」 |
| 期权情绪：Put/Call | CBOE 每日统计页 SSR HTML/RSC（解析 TOTAL/INDEX/EQUITY 与源日期 `selectedDate`；历史按 `?dt=` 补日期且校验同源日，见 §4f.25） | 无需 | 页面改版或 selectedDate 缺失 → 返回 None / 「—」并写 notes；源日期早于报告日记 `stale` |
| 跨资产：铜金比 / USD/JPY / USDCNY | Yahoo `HG=F` ÷ `GC=F`；`JPY=X`；`CNY=X`（即 USD/CNY，`dp=4`、`invert=true`） | 无需 | 失败 → 「—」 |
| 真实广度：S&P500 成分股日线 | Wikipedia `List_of_S%26P_500_companies`（wikitext，`{{NyseSymbol\\|X}}`/`{{NasdaqSymbol\\|X}}`）+ Yahoo 批量（8 并发，约 80s） | 无需 | 列表失败先读 `config/sp500_symbols.json` 缓存（上次成功抓取）；**无缓存才**回退 S&P100 近似并同步改写 `universe_label/universe_key`；个股失败剔除并记录 covered |
| 估值：`valuation` 字段＝标普500 滚动 PE（原口径保留） | multpl.com `s-p-500-pe-ratio/table/by-month`（HTML 表格）。**另**：`pullback.valuation_dj` 存独立日频雪球蛋卷估值（§4f.25），两者不混算、不替代 | 无需 | **双通道**（2026-11-25 起）：直连失败 → `r.jina.ai/<multpl url>` 文本代理读同一张月表，`transport="reader"`；两条都失败 → `valuation`「—」（蛋卷段独立降级判断） |
| 通胀预期 / 实际利率 | FRED `T10YIE` / `DFII10` / `DGS10`（日频，取 1500 条≈5.8 年） | FRED key | 失败 → 该图空白 |
| CPI 同比 | FRED `CPIAUCSL`（月度，40 期算同比） | FRED key | 同上 |
| 油/金/标普 5 年 | Yahoo `CL=F` `GC=F` `^GSPC`（range=5y） | 无需 | 同上 |
| 事件：宏观/财报日历 | Nasdaq `api.nasdaq.com/api/calendar/{economicevents,earnings}`（含一致预期） | 无需 | 单日失败跳过并写 notes |
| 事件：国债拍卖 | TreasuryDirect `TA_WS/securities/upcoming` | 无需 | 失败 → 该段为空 |
| 事件：FOMC | federalreserve.gov `fomccalendars.htm`（解析当月年份会议区间） | 无需 | 失败 → 该段为空 |

**说明**：2026-10-23 起 FRED 已恢复（10-21 实测全站维护，10-23 全面可用）。
`GSFCI`（高盛金融条件指数）FRED 返回 400，未接入；如需金融条件代理，用 NFCI 替代（已验证可取）。

## 4. 快照契约要点

必含顶层键：`date / date_display / generated_at / meta_chips / notes / market / sectors / ai_tech / liquidity / rates / calls`
（**2026-10-23 起 `debt` 键移除**；旧快照 20261021 仍含 debt，前端自动忽略。）

- `market.indices[].{key,name,price,d1,d5,d20,d60,rs20,spark}`；`market.cross[]` 同构（无 rs20）
- `sectors.grid[]`（11 只 SPDR 指标块）；`sectors.roll.{dates,rows[].cells,cum}`（5 日逐日涨跌 + **复利累计** `cum`；排序必须用 cum，日涨跌简单相加会在波动大时反转顺序，如 2026-10-23 的 XLP/XLB）
- `ai_tech.{mag7[],stocks[](19 只带 theme 标记),themes[](等权篮子 d5/d20/up20_count)}`；themes 已按 d5 降序
- `breadth.{date,universe,covered,adv,dec,flat,adv_ratio,pct_above_20,pct_above_50,pct_above_200,hi_52w,lo_52w,note}`
  - 口径＝S&P500 全成分股（维基列表，约 502 只），8 并发抓 1 年日线；停牌/退市剔除并写入 `covered`
  - **这是完整广度口径**，`structure` 里的 RSP−SPY 仅作相对结构线索，两者不可混用
- `shock.{scores{recession,panic,structural},totals,verdict{code,label,desc},items[{group,name,value,threshold,status,prev_status}],breadth_shape,delta{base_date,newly_triggered[],cleared[],scores_prev},note}`
  - 三套模板评分：**衰退**（2Y/10Y 5日、WTI 1周、HY OAS、200DMA 广度）、**恐慌**（美元、黄金、VIX/期限、VVIX、SOFR−IORB）、**结构性去AI**（AI 相对、等权相对、非AI、HY OAS）
  - `status ∈ {triggered, near, ok}`；verdict 取「命中率最高且 ≥40%」的模板，否则 unclear
  - **日变标注**：管线自动与上一交易日对比，写 `prev_status` 与 `delta.newly_triggered/cleared`；
    页面用「新增/解除」标签+顶部对比行呈现，让每日看报表就能发现升级信号，无需推送（用户 2026-11-06 明确不要提醒）
  - **两套口径不可混用**：`shock.verdict` 是驱动层判断；`structure.regime` 是当日广度形态（`breadth_shape` 字段并列展示）。11-05 即「驱动层结构性去AI + 形态层全面回落」
  - 阈值为启发式（来源：2020 疫情、2023 SVB、2024 套息、2025 解放日、2011 降级对照），**只用于监控升级，不作预测**
- `rates` / `rates_shadow`（2026-12-03 起）：`rates` 为财政部 H.15 同日曲线（正常路径）；
  `rates_shadow` 为 FRED 口径并行对照序列，字段 `source / transport / as_of / curve_date / curve /
  nom10 / real10 / be10_market / be10_implied / s2s10 / s3m10 / s20s30 / hist_10y / diff_vs_rates_bp`。
  - **影子序列不进入** `hist_10y` / `factor_hist` / `valuation.real10` / 任何阈值判定，前端不展示。
    唯一用途：`rates` 因源站故障为空时仍保留可审计的利率读数，并累计两源差值。
  - 两源本质同源（FRED 的 DGS 直接转录 par curve），**重叠期差值实测 0bp**：2026-12-03 核对
    10Y 259 期（2025-11-17→2026-11-30）、实际利率 60 期、盈亏平衡 60 期，全部 0.0bp；
    唯一差别是发布滞后一个交易日。切换判据与步骤见坑位 28。
- `inflation.{as_of,rates_as_of,rate_dates,latest{be10,real10,nom10,wti,gold,gold_oil,cpi_yoy,cpi_month},series{...},note,source}`
  - 日频 FRED 序列按**周频抽样**（每周最后观测，最多 300 点）；`cpi_yoy` 为月度同比（最多 27 个月）
  - **`latest` 的利率三件套取「三者共同最新日」**（`rates_as_of`）：FRED 的 `T10YIE` 常比 `DFII10/DGS10`
    提前一个交易日更新，各取末点会拼出跨日组合、恒等式不闭合（2026-11-09 实见 2.63 + 2.22 = 4.85 ≠ 4.86）。
    `rate_dates` 保留各序列真实末点便于审计；无交集时退回各自末点且 `rates_as_of=null`
  - **研判引用实际利率/盈亏平衡一律用 `rates.real10` / `rates.breakeven10`**（财政部同日曲线，与指数同日），
    不要用 `inflation.latest` 做恒等式拆解；`inflation.latest` 只用于描述序列方向与水平
  - `gold_oil_idx` / `spx_idx` 以序列首点=100 归一，仅用于相对表现，不可跨图比较绝对水平
  - **盈亏平衡 = 名义 − 实际，含通胀风险溢价与流动性因素**，不等于纯通胀预期；CPI 为月度、有发布滞后
- `valuation.{pe,pe_date,pe_pct10y,earnings_yield,real10,erp_vs_real,hist[{date,pe}],note}`
  - 滚动 PE 来自 multpl（**月度**，最新值可能带 † 估算标记）；`erp_vs_real = 100/PE − 10Y 实际利率`
  - **`valuation.source` / `transport ∈ {direct, reader}`**（2026-11-25 起）：`reader` = multpl 直连不可达、
    经 `r.jina.ai` 文本代理取回**同一张月表**（同源同序列，PE 口径与 10 年分位不变），顶层 `notes` 会写一条说明。
    **看到 `transport="reader"` 不是降级**，PE / `pe_pct10y` / 盈利收益率 / 估值利差照常引用。
    `MIN_PE_POINTS=120` 防残页算出错误分位。
- `events.{window[2],items[{date,type,label,detail,time}],note}`；`type ∈ {fomc, auction, macro, earnings}`
  - 宏观/财报来自 Nasdaq 日历（含**市场一致预期**），拍卖来自 TreasuryDirect（无拍卖日时退化为发行日，label 会写「发行」），FOMC 来自美联储官网
  - 仅保留未来事件，最多 60 条
- `liquidity.{as_of,funding{sofr{value,date,chg20_bp},effr,iorb,sofr_iorb_bp},balances{walcl,tga,rrp,reserves,net_liquidity_bn,net_liquidity_hist[],dates{},note},credit{hy_oas,hy_oas_chg20,date},vol{move,vix,vix_date,vix3m,vix3m_date,vix3m_src,term,term_note,skew,skew_date,vvix,vvix_date,put_call{total,index,equity,date,stale,ma10,ma10_as_of,zone}},cross_asset[],ratios[],styles[],rotation{...}}`
  - `vol.term` 仅在 VIX 与 VIX3M **同一交易日**时计算（优先 Yahoo 同日 ^VIX3M，回退 FRED VXVCLS 并带各自日期）；日期不一致时 `term=null` + `term_note`，**禁止据此判断期限结构**
  - `balances.dates` 记录 WALCL/TGA/RRP/准备金各自时点；`balances.note` 声明「代理指标，非银行准备金、非股市资金流」
  - `cross_asset`：copper_gold（`HG/GC×1000`，上行=增长/再通胀）、usdjpy（`JPY=X`，急跌=套息平仓）
  - ratios 键：highbeta（SPHB/SPLV）、discretionary（XLY/XLP）、tech_defensive（XLK/XLP）、credit（HYG/IEF）、breadth（RSP/SPY）
  - styles 键：defensive（XLP/XLU/XLV/XLRE）、cyclical（XLI/XLB/XLE/XLF）、growth（XLK/XLC/XLY），等权
  - `rotation.state ∈ {risk-on, risk-off, neutral}`：成长−防御 5日 <−0.3pp = risk-off，>0.3pp = risk-on
- `structure.{as_of,index{spx_d1,rsp_d1,spy_d1,spread,sector_up,sector_total},ai_chain{basket_d1,vs_spx_d1},non_ai{basket_d1},dispersion{cs_std,z2_count,universe,note},breadth_note,regime{code,label,desc},watchlist[{group,group_name,ticker,name,price,d1,d5,d20,rs20,spark}]}`
  - `regime.code ∈ {structural-deai, mixed-pullback, broad-riskoff, broad-riskon, narrow-rally}`：
    指数跌+等权涨(>0.2pp)=结构性去AI；指数跌+等权跌但 **AI 超指数 >0.3pp 或 `sector_up≥3`**=分化回落；
    指数跌+等权跌且逆势稀少=全面避险；指数涨+等权涨=全面 risk-on；指数涨+等权落后=窄幅抱团。
    上行与下行同一纪律：**`structural-deai` 与 `broad-riskon` 都要求等权实际上涨**（2026-11-02 两次收紧），
    只看 `spread>0.2` 会把「等权相对抗跌」误判成「等权上涨」；等权下跌时一律按分化回落／全面避险／窄幅抱团分流。
    **2026-11-10 起上行分支由广度裁决**（`classify_regime(..., adv_ratio)`，需在 `build_breadth` 之后调用）：
    `adv_ratio ≥ 60%` 直接判 `broad-riskon`（多数个股上涨＝扩散，不因价差落在 ±0.2pp 噪声区而翻成抱团）；
    `adv_ratio < 45%` 且价差未显著为正判 `narrow-rally`；45–60% 的模糊带仍用价差仲裁；
    `adv_ratio` 缺失时退回纯价差规则（向后兼容历史回放）。触发原因：2026-11-09 SPX +2.35 / RSP +2.27
    （spread −0.10）被判「窄幅抱团上涨」，而其 desc「少数权重股拉动」与 84.3% 上涨面、11/11 板块相反。
    **RSP−SPY 只是相对结构，不等于市场广度**（见 `breadth_note`）。
    **标签一律照录（2026-12-10 定，不改规则）**：`regime.label` 是机械仲裁结果，研判正文、前端与任何汇报
    都不得改判、不得重算，也不得为贴合叙事替换标签。当模糊带内价差落在 ±0.2pp 而给出与形态不完全贴合的标签时
    （实例 2026-12-09：SPX +0.01 / RSP +0.22 / spread +0.17 / adv_ratio 48.2% → `narrow-rally`，
    而等权实际上涨、259 只下跌），处理方式固定为：标签照录，只在 `calls.cards[].b` 里注明「标签与形态的差异」
    并按广度读数描述形态。改判属于代码变更（`classify_regime` + `tests/test_us_market_regime.py`），不是日更动作。
  - 观察池分组：breadth（RSP/IWM/SPY）· defensive（SCHD/VTV/XLU/XLV/XLP/IXJ）· real_assets（TIP/GSG/PICK）· ai_offense（SMH/SOXX/DRAM/MTUM/SPHB/XLK）
  - **离散度 z≥2 是跟踪池口径（约 55 只），不是全市场成分股**；用于相对比较，不可等同于「155 只标普成分股 >2σ」的官方统计
- `rates.{curve,curve_1w,curve_1m,curve_1y,spreads{ s2s10,s3m10,inverted },hist_10y,hist_2y,real10,breakeven10,term_premium10,factor_hist{nominal,real,breakeven}}`
- `calls`：`{cards:[{tag,cls,h,t,b,e}]×3, sig:{t,b}}`；机器管线产出时恒为 null，由自动化 agent 撰写后经
  `scripts/apply_us_market_calls.py` 合并（第三方 AI 接手时**必须补这一步**，否则第⑧板块只有占位文案）。
  校验规则：cards 3–4 条、cls ∈ {over,watch,reduce}、每条 b ≥40 字（强制引用快照数字）、sig 双字段齐全。
  主题分配：结构 / 利率 / 流动性 各一条；e 必须写可执行的确认或证伪阈值。
  `h` 标时间维度，取值限于六个字符串：`1D`、`5D`、`20D`、`1D / 5D`、`5D / 20D`、`20-60D`
  （脚本按 `ALLOWED_H` 白名单校验，越界报错退出）；每条必须有 h，单日反向不推翻 20–60 日判断。

## 3b. 广度口径切换（默认 S&P500 全成分股，可选 sp100 加速）

| 口径 | 触发方式 | 覆盖 | 耗时 | 适用 |
|------|----------|------|------|------|
| `sp100`（可选·近似） | `--breadth-universe sp100` / 环境变量 `US_BREADTH_UNIVERSE=sp100` | 95 只蓝筹（自维护 OEX 近似，季度复核） | ~15s | 仅快速手工复盘；**会高估广度**（10-30 实测 +5.2pp） |
| `sp500`（默认） | 默认；或显式 `--breadth-universe sp500` | 约 502 只（维基官方成分，本地缓存兜底） | ~80s | 日更标准口径，**跨日可比** |

- 切换后快照 `breadth.universe_key/universe_label/upgrade` 会同步变化，页面第⑥板块会显示当前口径与升级入口。
- 自维护清单：`SP100_LIST`（季度复核一次；官方 OEX 名单需 S&P DJI 授权，维基无该页）。
- 全管线耗时以 ACM 10MB 下载与 60+ 标的采集为主（约 3 分钟），广度只占其中 15–80s。

## 3c. 外部数据源评估（2026-10-25，用户新接 MCP）

| 缺口 | 候选源 | 实测结论 | 可用性 |
|------|--------|----------|--------|
| 个股估值分位 | **Wind MCP** `get_stock_fundamentals` | AAPL.O：PE(TTM) 39.36、近 5 年分位 97.85%，PB 分位 68.58% —— 数据完整可用 | ✅ 仅代理侧（无法进 07:00 脚本）；单标的查询，适合每周/每月手工刷新重点股 |
| 自由流通市值权重 / 指数贡献 | Tushare `us_daily_adj` | **无接口权限（40203）** | ❌ |
| 美股行情/PE/市值 | Tushare `us_daily` | 可用但**限频 1 次/分钟**，批量 100 只需 100 分钟 | ❌ 不适合日更 |
| 指数成分权重/涨跌贡献 | 通达信 `tdx_security_deep_info` | 指数查询缺 `stock` 参数，工具侧未打通 | ❌ 暂不可用 |
| 盈利预测修正 | Tushare `forecast`/`index_weight` | 仅 A 股；美股无一致预期修正 | ❌ 需 LSEG/FactSet/Visible Alpha |
| ETF 资金流 / gamma / 0DTE | — | 无免费源 | ❌ 付费 |

**结论**：新接 MCP 只能补「个股估值分位」（Wind，代理侧手工刷新），其余缺口仍需付费源或工具侧修复。

## 3d. 富途 MCP 覆盖评估（2026-11-02 实测）

完整评估见 `docs/us-market-futu-coverage-20261102.md`。要点：

- **可替代**：指数/ETF/个股日线与多周期涨跌、11 板块、Mag7 与 AI 链、VIX/VIX3M/VVIX/SKEW（同日同源）、S&P500 全成分股涨跌家数（`index_raise_count/fall_count`，1 次调用）、指数 PE 日频 10 年分位。
- **不可替代**：FRED 全系（SOFR/EFFR/IORB、WALCL/TGA/RRP、HY OAS、TIPS 实际利率、盈亏平衡、CPI）、财政部全期限曲线（富途只有 3M/5Y/10Y/30Y 四个 Cboe 点位）、ACM 期限溢价、MOVE、DXY、拍卖日历、财报日历、Put/Call。
- **架构约束**：MCP 走远端 OpenD（本机 `→ 123.249.42.199:11111`），本机无 `futu` SDK，**脚本无法调用**，只能由 agent 在会话内用。因此定位是**校验层**，不接管 07:00 采集。
- **校验工具**：`scripts/check_us_market_futu.py --date YYYYMMDD`（读 `tmp/futu_<date>.json`，输出 `tmp/futu-crosscheck/<date>.md`，不写快照）。CRIT 三类：读数日期与快照不符、指数收盘对不上、广度口径降级且 adv_ratio 偏差 >5pp。

## 4b. 口径纪律（防误读·2026-10-25 固化）

1. **日期对齐**：跨序列比较前先核对日期；`term=null` 时不得判断期限结构（10-23 曾出现 VIX 10/23 与 VIX3M 10/22 混比）。
2. **收益率与价格反向**：收益率高=价格低，禁用「贵/便宜」；20Y>30Y 只能写「长端凸点 / 20Y−30Y 价差」，**不是倒挂**，也不能单独证明供给冲击。
3. **利率两套分解不可相加**：A（名义=实际+盈亏平衡，恒等式）与 B（ACM：预期短端路径+期限溢价）分开陈述。
4. **比值只谈变化**：SPHB/SPLV、XLY/XLP 等比值绝对水平无统一经济含义，禁写「比值>1=进攻」。
5. **广度口径**：`breadth` 段为个股口径（默认 S&P500 全成分股，sp100 仅快速手工），引用须带 `universe_label`；`structure` 里的 RSP−SPY 只是相对结构线索，**不能替代广度**，也不得据此断言「市场广度」。
6. **「全面避险」判定门槛**：指数跌 + RSP 跌 + AI 链跌 + `sector_up≤2` 同时成立；否则用「结构性去AI / 分化回落」。
7. **流动性为代理**：净流动性≠银行准备金≠股市资金流；引用须带 WALCL/TGA/RRP 各自日期。
8. **研判分时间维度**：每条标注 h（1D/5D/20D），单日反向不推翻 20–60 日判断。
9. **广度必须用 `breadth`**（成分股口径，默认 S&P500 全成分股，sp100 仅快速手工）：RSP−SPY 只是相对结构；判断「权重拖累 vs 广泛下跌」看 `adv_ratio` 与 200 日均线上方占比，引用时须注明 `universe_label`。
10. **估值只作约束**：PE 为滚动月度、`pe_pct10y` 为近 10 年分位；ERP=盈利收益率−实际利率。缺个股估值分位与盈利预测修正，不能据此断言「贵/便宜」。
11. **事件需带日期与来源**：预期值来自 Nasdaq 汇总，写作「市场一致预期」；无实际值与 surprise 统计，不得事后诸葛式归因。
    引用前先看日期是否为交易日：Nasdaq 日历的 `date` 存在**整体后移一天**的实例（见 §5 坑位 22），
    **落在周末的宏观条目一律不得当作「未来事件」，也不得作为催化剂写进研判**；宁可不引用，也不要以周六日期断言「待公布」。
12. **通胀链条不可当因果**：油价→盈亏平衡是经验传导；黄金与实际利率的机会成本关系近年有漂移（央行购金、地缘溢价）；
    CPI 为月度同比、有发布滞后，不能用于判断当日行情。引用 `inflation` 时必须注明是「盈亏平衡」而非「通胀预期」本身。
13. **实际利率/盈亏平衡只有一个引用口径**（2026-11-10 固化）：写研判做「名义 = 实际 + 盈亏平衡」拆解时，
    一律取 `rates.real10` / `rates.breakeven10`（财政部当日曲线，与 `rates.curve.date`、指数同日，三项可闭合）；
    `inflation.latest` 是 FRED 口径、按三者共同日期对齐（`rates_as_of`），通常比快照晚一个交易日，
    只用于描述序列方向与水平，**不得**与 `rates.*` 混用或相互校验。两套数同时出现在一段话里即视为错误引用。

## 4d. 中国变量口径（2026-11-10 决策：只加 USDCNY，不加 PBOC 流动性）

实测日收益相关性（Yahoo 2 年 / 近 6 个月）：SPX vs 铜 **+0.29 / +0.53**；SPX vs USDCNY −0.03 / −0.17；
SPX vs 恒生 +0.06 / −0.04。结论：**中国流动性对美股日频传导不可测**，不设 PBOC 面板。

- 页面上只保留 `liquidity.cross_asset` 的 `usdcny`（USD/CNY），定位是「中国风险偏好温度」，**不是流动性指标**。
- 方向语义：USD/CNY 上行 = 人民币走弱 = 风险偏好降温；因此该卡片 `invert: true`，状态 chip 取反。
- 唯一有解释力的桥梁是商品（铜），已在铜金比与金油比中体现；若要做「中国信用脉冲」，走代理侧月度快照
  （Tushare `sf_month` / Wind），不进 07:00 日更管线。

## 4c. 冲击诊断口径（2026-11-06 新增）

判定「衰退交易 / 恐慌交易 / 结构性去AI」看跨资产**签名**，不看跌幅大小：

| 模板 | 必须同时出现 | 本项目当前阈值 |
|------|--------------|----------------|
| 衰退 | 短端利率大幅下行 + 商品跌 + 信用走阔 + 广度破位 | 2Y 5日 ≤−20bp、10Y ≤−15bp、WTI 1周 ≤−8%、HY OAS ≥3.8% 或 20日+50bp、200DMA 上方 <45% |
| 恐慌/流动性 | 美元急升 + 黄金被抛 + 波动率极端 + 资金价格恶化 | DXY ≥+1%、黄金 ≤−2%、VIX≥32 且 term≥+3、VVIX≥140、SOFR−IORB≥+10bp |
| 结构性去AI | **直接证据**：AI 跑输 **或** 等权抗跌（背景条件只作约束，不计分） | 直接：AI−标普 ≤−2pp、等权−标普 ≥+0.5pp；背景：非AI ≥−3%、HY OAS <3.6% |

**纪律**：① 三个模板可同时部分命中，取证据最强者，并保留 `near` 项观察；② 单日跌幅不构成判定依据
（2026-11-05 标普 −4.36%，但 2Y 仅 −12bp、油价反弹、美元持平、黄金上涨 → 衰退 2/5、恐慌 0/5、结构性 direct 2/2）；
③ 诊断只回答「当前像什么」，不回答「接下来会怎样」；④ **结构性必须有直接证据**（2026-11-20 修正，见 §4f）：
旧实现把「非AI 未同步崩」「HY OAS <3.6%」两个否定性背景条件与两项核心条件等权计分，
市场温和下跌即自动满足 2 项 → 2/4 = 0.5 越过 0.4 阈值 → 标「多数确认」。实测 11-06 至 11-19 连续 11 份快照
全部输出该标签，其中 11-09（广度 84.3%）、11-11（AI 链跑赢 4.00pp）是**上涨日**。
现规则：直接证据 0 项一律不参评（`evidence.direct = 0`），上涨日不参评，2 项一律不称「多数确认」。
**读法：先看 `evidence.direct`（满分 2）与 `verdict.grade`，再看 `delta`；与 `structure.regime` 分开陈述。**

## 4e. ETF 比值与原油口径（2026-11-19 新增）

### ETF 结构比值（快照 `etf_ratios`）

- 9 组：`SMH/SPY`、`IWM/SPY`、`KRE/XLF`、`GDX/GLD`、`MAGS/SPY`、`IBIT/SPY`、`XLE/SPY`、
  `XLU/SPY`、`XBI/SPY`；与 `RISK_RATIOS` 的 5 组互补，不重复。
- **只输出 `d5` / `d20` / `z60`，不输出「比值 > 1 代表什么」**：绝对水平无统一经济含义（§4b 规则 1）。
- `z60` = 当前比值相对过去 60 个交易日的标准化偏离；样本 <30 个交易日返回 `null`，
  前端标「样本不足」（MAGS 2023-04、IBIT 2024-01 上市，早期 `--date` 回放会命中）。
- `d20` 是**比值本身**的百分比变化，不是相对强弱 pp；两者在快速分化时排序会不同。

### 原油与成品油（快照 `oil`）

- 价格/裂解：Yahoo 连续合约 `CL=F` / `BZ=F` / `RB=F` / `HO=F`（5y）。裂解为**美国口径**：
  汽油 `RB×42 − WTI`、馏分油 `HO×42 − WTI`（美元/桶）；与 ICE 欧洲柴油裂解
  （Gasoil/Brent，美元/吨 ÷ 7.45）**不可直接比较**，量级差可达 10–15 美元。
- 裂解必须同时给**绝对水平 + 5 年分位**：从 103 降到 80 与从 10 降到 7 是两件事——
  前者仍在 90+ 分位，炼厂加工吸引力仍高，不会因「裂解下降」就降负。只报变化会误导。
- 库存/炼厂：EIA `hist_xls` 静态文件（`WCESTUS1w` / `WGTSTUS1w` / `WDISTUS1w` / `WCRRIUS2w`），
  周度、无需 API key。**FRED 已不再分发这四条序列**（2026-11-19 实测返回
  `Bad Request. The series does not exist.`），不要再回头去 FRED 找。
- 周度数据发布滞后 5–9 天（周三/周四），`inventory_dates` 与 `oil.as_of` 通常不等；
  前端必须分别显示数据日，不得把周度库存说成「当日」。
- `verdict` 是**规则判别**，不是预测：三类情形各 3 个条件，≥2 且唯一领先才成立，否则 `mixed`。
  「炼厂复产」与「终端需求转弱」的差别只在**炼厂投入方向**：投入升=复产（对油价偏多），投入降=需求弱（偏空）。
- `gaps` 必须随快照发布：新加坡 MOPS 柴油、Dubai 月差、中东装船到港、ICE 欧洲柴油、战争险保费
  均无免费源；任何「亚洲受影响最大」的结论在本站**不可验证**。
- `brent_wti_d20` 是价差本身的百分比变化，价差接近 0 时会被放大；解读跨区价差优先看绝对美元变化。

## 4f. 口径修正与版本冻结（2026-11-20，外部审计后）

五处改动，均可用快照字段复核。

### 4f.1 结构性判定只计直接证据
见 §4c 纪律 ④。字段：`shock.evidence.{direct,context,reason}`、`shock.verdict.grade`
（`sufficient` = 直接 2/2，`partial` = 1/2）。**`shock.scores.structural` 的满分是 2，不是 4**；
前端 chip 显示「结构性 直接 x/2 · 背景 y/2」，不再出现 2/4 这种误导性比例。
历史快照**不改写已发布判定**，只在 `shock.superseded` 里标注按新口径的结果
（`old_label` 保留原始值供回测使用）。

### 4f.2 SOFR−IORB 必须同日
`liquidity.funding.sofr_iorb_bp` 只在 `sofr.date == iorb.date` 时计算，否则 `null`，
并写 `sofr_iorb_basis: {same_day, a_date, b_date, note}`。
背景：SOFR 通常 T+1、IORB 可到当日，各取末点会拼出跨日利差——11-19 快照曾用 SOFR 11-18 对 IORB 11-20
输出 0.0bp，正文写成「为 0bp」。**派生利差一律先校验双方观测日**，这是本月第二次同类错误
（第一次是 11-10 的利率三件套，见 `align_rate_triplet`）。

### 4f.3 首次发布版冻结
- `snapshots/first/YYYYMMDD.json` 保存**首次发布**的完整快照，只在首次发布时写入，重建不覆盖。
- 主文件每次重建追加 `revisions[{at, kind, previous_generated_at, added_fields, dropped_fields}]`，
  并保留 `first_published_at`。
- 用途：研判正文引用的是首次发布时的数字，重建会改变它们（11-18 的 WTI 由 −4.79% 修订为 −4.26%）。
  复盘/回测一律用 `first/` 版本，页面展示用主文件版本，两者差异在 `revisions` 里可查。
- `--force` 重建会覆盖 `calls`（写入 rules 兜底版）；重建后必须重新 apply 人工研判。
- **2026-12-08 起 `--force` 加硬校验**（坑位 30）：只能重建「其后没有更新快照」的最近交易日，
  历史时点直接 FATAL；且实时路径新增「晚于美东交易日的日线一律截断」。修历史快照的路径固定为
  `first/YYYYMMDD.json`（或 git 回滚）→ 重跑 `apply_us_market_calls.py`，不再用 `--force`。

### 4f.4 研判正文的数字复核
`apply_us_market_calls.py` 在写入前把正文里的当日锚点（`put/call`、`SOFR`、`IORB`、`HY OAS`、`WTI`、
`index`/`equity` 比值）与快照字段比对，差异写入 `calls.audit.number_mismatches` 并在 stdout 告警。
不阻塞（正文可能合理引用历史日期），但前端会提示「正文有 N 处与快照字段不一致」。
已知实例：11-18 正文写 put/call 0.98（index 0.98 / equity 0.71），字段实为 1.05 / 1.14 / 0.72。

### 4f.5 仓位类卡片必须声明作用范围
`cls` 为 `reduce` / `over` 的卡片需带 `target`（作用对象）、`horizon`（有效期）、`expire`（退出/恢复中性条件）。
缺失不阻塞但记 warning，并写入 `calls.audit.warnings`。
背景：结构卡与流动性卡同时给 `reduce`，依据分别是股票趋势与信用走阔；不写明作用对象会变成对同一风险的重复减仓。

### 4f.6 估值利差按公式命名
「盈利收益率 − 10Y 实际利率」在快照与页面均称**估值利差**，不再称 ERP。
理由：滚动盈利收益率与实际国债收益率之差只是估值比较指标，不是预期股票超额回报；
其十年分位主要来自月度 PE（multpl），不是日频数据。

### 4f.7 跨资产因果表述纪律（审计 P1-5）
- **「拆杠杆 / 被迫平仓 / 抵押品压力」只能写成待验证假设**，不能写成结论。
  需要持仓或融资证据才能升级：CFTC 持仓报告、prime broker 融资余额、ETF 申赎、repo 成交量。
  现有快照**没有任何一项**，故此类表述必须带「假设」前缀并列出所需数据。
  反例（2026-11-19）：卡片标题「黄金单日 −5.56%：卖的是抵押品，不是观点」——当日只有价格，
  没有持仓或融资数据，无法区分「抵押品抛售」与「观点转向」。
- **任何「背离」判断必须同起止日**：HY OAS 两日 +20bp 与 SPX 单日 −0.23% 不是同一窗口，
  不能直接对比。正确写法是「11-13 至 11-17 HY OAS +20bp，同期 SPX −x%」。
  快照的 `liquidity.credit.hy_oas_chg20` 是 20 日窗口，引用时须与 20 日 SPX 变动并列。
- 「名义 = 实际 + 盈亏平衡」的分解可用（同日恒等式闭合）；ACM 期限溢价是模型分解，
  日期滞后一日，**两者不可相加、也不用于解释当日行情**（已在 §4b 固化，此处重申）。

### 4f.8 样本口径固定与 AI 束三层拆解（审计 P1-4）
- **离散度池固定为 `fixed-v1-2026-11-20`（49 只）**：MAG7 + AI 篮子 + 观察池 + 11 个 GICS 行业 ETF。
  剔除两类：ETF 比值工具（IBIT/MAGS/GDX/KRE/XBI 等，衡量比价）与流动性代理（VIX/DXY/铜金/油）。
  字段：`structure.dispersion.{pool_key, pool_expected, pool_missing}`。
  **断点在 20261120**：此前 57（10-22~11-09）→ 58（11-10）→ 64（11-18，加入 9 只 ETF 比值标的），
  池扩充本身会改变 z≥2 计数与横截面标准差；跨断点的差异不得解释为分化变化。
- **广度跨日可比标记**：`breadth.cross_day = {base_date, prev_universe_key, cur_universe_key, comparable, note}`，
  由 `mark_breadth_cross_day()` 生成。`comparable: false` 时（sp100 ↔ sp500 切换），
  前端显示「口径切换，跨日不可比」——95 只近似口径会高估广度约 5pp。
- **AI 束三层拆解**（`structure.ai_chain`）：
  | 字段 | 比较对象 | 剥离掉什么 |
  |---|---|---|
  | `vs_spx_d1/d20` | 市值加权标普 | 无（含行业、大小盘、权重方法、选股四类差异） |
  | `vs_xlk_d1/d20` | 科技行业 ETF | 剥离行业与大盘，剩科技内部选股 |
  | `vs_sector_matched_d1/d20` | 按 AI 篮子行业权重持有 XLK/XLU | 剥离行业配置，剩纯选股效应 |
  `industry_mix` = {XLK: 16/19, XLU: 3/19}——VST/CEG/GEV 是电力股（属 XLU），
  不按行业拆会让「AI 跑输」被误读成「科技走弱」，实际可能是电力股拖累。
  篮子等权、指数市值加权；`d20` 是成员收益均值，未做再平衡。

### 4f.9 原油流量序列与信用-股票同窗口对照（审计 P2-6 / P1-5）
- **`oil.refinery_ops`（2026-11-20 新增）**：EIA 三条周度序列——
  `WPULEUS3w` 炼厂开工率（%）、`WGFUPUS2w` 汽油隐含需求、`WDIUPUS2w` 馏分油隐含需求（千桶/日）。
  与库存表同结构（`value/m4/yoy/dev5y/date/spark`）。
  **为什么必须加**：库存累积既可能是供应过剩（需求稳），也可能是需求下滑，单看库存分不出。
  开工率是供给端（复产程度），product supplied 是消费端（EIA 口径隐含需求），两者同看才能定性。
- **三情形条件数改为 4 / 3 / 4**，判定要求「≥2 条且占该情形 ≥60%」——
  避免 2/4 与 2/3 被当成同等证据。新增条件：炼厂复产加「开工率 4 周 > 0」，
  终端需求转弱加「成品油隐含需求 4 周 < 0」。
  **注意：两种情形可以同时高分**（炼厂满负荷 + 需求下滑），这正是「裂解从 103 降到 80 但炼厂不降负」
  的机制；页面并列展示，`verdict` 只取比例最高且唯一领先者。
- **`liquidity.credit_equity_compare`（2026-11-20 新增）**：HY OAS 与 SPX 按 **1 / 5 / 20 日同一窗口**
  成对输出，并分别标注两端日期。HY OAS 来自 FRED，通常滞后 SPX 一日，故 `same_dates` 常为 false。
  **禁止再用不同窗口对比**：11-18 研判的「HY OAS 两日 +20bp 对 SPX 单日 −0.23% 属背离」不成立——
  按 20 日同窗口重算，HY +20bp 与 SPX −6.36% 是同向的（都指向风险上升）。

### 4f.10 信号存档与结算（审计第三节 benchmark 建议）
- **目的**：回答「reduce 到底有没有价值」。审计原文要求「从下一可交易时点计算净收益、
  最大回撤、换手和错过反弹的成本」——在拿到历史信号存档之前，任何结论都是空谈。
  历史研判从未存档（`tmp/` 只有 3 份），所以从 2026-11-20 起每日自动记录。
- **文件**：`us-market/data/signal-log.json`（逐条明细）+ `dashboard-meta.json` 的 `signalStats`（聚合，
  前端不必额外请求）。由 `scripts/build_us_market_signal_log.py` 生成，管线每次跑完自动调用。
- **口径（三条硬约束）**：
  1. **只用当时发布的 `cls`**（取自快照 `calls.cards`，结构卡优先），不得用事后重算的判定——
     否则就是前视污染。
  2. 结算按「之后第 N 份快照」取 SPX 收盘，天然跳过周末与休市；缺后续快照时不产出半截值。
     **存档必须在研判写入后重建**（见 §5 坑位 23）：fetch 阶段的 `calls` 是规则版，先建存档会把
     `rules-v1` 的 `cls` 当成「当时发布的判定」，2026-11-20 实测记成 watch 而实际发布 reduce。
  3. 信号在北京时间次日 07:00 发布，美东已收盘，最早可成交是同日开盘。用收盘结算属**保守口径**，
     T+1 含发布后不可得的隔夜跳空，**只作方向参考**；T+5/T+20 才用于判断区分力。
- **不声称的事**：不含交易成本、不含仓位幅度、不与「固定 β 组合」比较（缺历史持仓数据）。
  它只回答「信号方向与后续市场收益是否一致」，不等价于组合收益。
- **样本门槛**：结算样本 <10 条时只看记录、不下结论（`stats.min_sample`）。
- 当前读数（2026-11-20）：21 条记录、20 条已结算；reduce 组 T+1 均值 −0.94%、
  下跌占比 77.8%（9 条），watch 组 +0.19%、45.5%（11 条）。与审计报告独立测算
  （reduce −0.80%、watch +0.19%）方向一致，但 watch 组 T+5 均值 −1.07%、下跌 80%，
  说明 5 日维度区分力弱于 1 日，尚不足以支撑仓位幅度。

### 4f.11 期限结构三点与双向清单（2026-11-21）
- **`liquidity.vol.vix9d` / `vix9d_term` / `term_structure`**：加 CBOE `VIX9D`（9 日波动率），
  期限结构由两点（30D / 3M）变三点（9D / 30D / 3M）。`vix9d_term = 9D − 30D`，
  正值=近端更贵=倒挂。**为什么必须加**：近端恐慌在 9D 端最陡——2026-11-20 实测
  9D 40.72 对 30D 35.89（差 +4.83），前一日只差 −0.61；只看 `term = 30D − 3M`（当日 +4.95）
  会把这个裂口平均掉。VIX9D 与 VIX 日期不一致时 `vix9d_term` 置 null，不跨日相减。
- **`checklist`（双向确认）**：左侧「风险升级 4 项」（相关性抬升 / 近端倒挂 / 波动率极端 /
  广度断裂），右侧「修复确认 4 项」（近端收敛 / VVIX 回落 / 信用稳定 / 广度修复）。
  与 `shock` 分工：shock 回答「当前像哪类冲击」，checklist 回答「还在加速还是已修复」。
- **措辞纪律**：广度未修复时只说「修复条件多数成立（广度未修复，不构成确认）」，
  不说「确认」。反例：2026-11-18 该清单命中 3/4（近端收敛、VVIX 回落、信用稳定），
  两个交易日后 SPX −3.70%——「条件多数成立」不等于「已止跌」。
- 条件全部来自快照现有字段；**不含 Gamma / GEX / 做市商持仓**，那需要付费源或自算近似，
  已列入 `oil.gaps` 同类的口径缺口，不做。

### 4f.12 CBOE CSV 列式坑（2026-11-21 修复）
CBOE 的 `_History.csv` 有两种列式：
- `SKEW` / `VVIX`：`DATE,<VALUE>`（两列）
- `VIX` / `VIX9D`：`DATE,OPEN,HIGH,LOW,CLOSE`（五列）

原 `fetch_cboe_history` 硬取 `r[1]`，对五列文件取到的是 **OPEN 而非收盘**：
2026-11-20 的 VIX9D 因此被读成 31.36（开盘），真实收盘 40.72，近端倒挂从
「不成立」翻成「+4.83 成立」。现按表头定位 `CLOSE` 列，无该列才退回第 2 列。
**教训**：CSV 只按位置取值而校验列名，遇到同源不同格式会静默取错列。

### 4f.13 流动性的历史分位（2026-11-23）
- **`balances.net_liquidity_pctile`**：净流动性（WALCL − TGA − RRP）在 2002-12 以来
  1,249 个周度观测中的分位。0 = 历史最紧，100 = 最松。
- **`balances.reserves_ratio_pct` / `reserves_ratio_pctile`**：准备金 ÷ 银行总资产
  （FRED `WRESBAL` ÷ `TLAACBW027SBOG`），周度，2002-12 起同样 1,249 个观测。
- **为什么加**：绝对规模不能跨周期读。美联储资产负债表扩张后，「5,824bn」在 2020 年是峰值、
  在 2007 年是 6.6 倍差距；只有分位能回答「现在算紧还是松」。
- **两个口径会给出不同答案，这是信息不是噪音**。2026-11-20 实测：
  净流动性 **79.2% 分位（偏松）**，准备金占银行总资产 **11.4%、仅 42.2% 分位（中性）**。
  差异来自分母：银行总资产在扩张，准备金相对规模只是历史中位，而净流动性受益于
  WALCL 仍高、TGA 偏低、RRP 接近 0。**引用时必须写明用的是哪个口径。**
- **取数与体积**：分位用长序列算（`WALCL`/`WTREGEN`/`WRESBAL` 各 1,300 条、
  `RRPONTSYD` 4,000 条、`TLAACBW027SBOG` 3,000 条），但快照只存最近 80 点
  （`net_liquidity_hist` / `reserves_ratio_hist`），体积稳定在约 2KB/序列。
- **不要合成单一总分**：外部看板把 12 个指标加权成 0–100，其「0 分极紧」与我们
  79% 分位的净流动性并存——因为它的低分主要来自信用利差、美元、VIX 等**价格类**指标。
  数量与价格必须分开陈述，合并会抹掉「数量宽松 + 价格紧张」这个关键结构。

### 4f.14 流动性前瞻（2026-11-23）
- **`balances.outlook.forecast`**：净流动性外推。用最近 4 周与 13 周的平均周变化各推一条路径，
  输出 4 周 / 13 周后的**区间**（两条路径包住）与对应历史分位。
  **不做单点预测**：财政收支有季节性（税期、发债、债务上限），单条线性外推只会给出假精确。
  字段：`base_bn`、`base_pctile`、`rate_per_week.{w4,w13}`、`paths[].{weeks,low_bn,high_bn,pctile_low,pctile_high}`。
- **`balances.outlook.auction`**：未来 14 天中长期国债（Note/Bond/TIPS）拍卖的**毛发行额**。
  明确不是净供给——不含到期量与短期国库券，只能作为「抽水方向的上界」。
  金额来自 `fetch_treasury_auctions` 新增的 `amount_bn`；旧快照缺该字段时只显示笔数。
- 2026-11-20 实测：base 5,824.5bn（79.3% 分位），周速度 4 周 +5.78 / 13 周 +2.52，
  → 4 周后 5,835–5,848（80.0–80.4% 分位）、13 周后 5,857–5,900（80.8–82.1%）。
- **没做债务上限日期**：它不在任何可取的数据源里，属政策判断。宁可缺，不编造。
  要加需先确认财政部 QRA 与当前暂停/生效状态，并在字段里注明来源与不确定性。

### 4f.15 事件实际值（2026-11-25，A1）
- **窗口**：`fetch_macro_events(days=7, past_days=3)` —— 过去 3 天 + 未来 7 天。
  过去的日期 Nasdaq 才返回 `actual`，这是「今天有没有新数据」唯一可核对的硬来源；
  没有它，日报只能凭记忆写「今天无数据」。
- **字段**：事件项新增 `actual` / `consensus` / `previous` / `surprise` / `surprise_unit`。
  `detail` 拼成「公布 X · 预期 Y · 前值 Z」，前端直接渲染，不需要额外列。
- **两个必须记住的坑**：
  1. **`&nbsp;` 占位**：未来事件的 actual 不是空串而是 HTML 实体 `&nbsp;`，
     不清洗会显示成「公布 &nbsp;」。`_clean_econ()` 统一处理 `&nbsp;` / `\xa0` / 占位符。
  2. **当天及未来也会被填 actual**：2026-11-25 10:00 ET 的 CB Consumer Confidence
     在美东尚未发生时就已带 `actual=103.3`，无法区分是本期值还是预填值。
     **只对严格早于今天的日期取 actual**，当天及未来一律置 None。
     自动化在美东收盘后（北京 07:00）运行，不影响当日数据的次日呈现。
- **预期差覆盖率有限**：实测 2026-11-20，美国 22 条事件中只有 6 条同时有 `actual` 与
  `consensus`（约 27%）。`surprise` 只在两者单位一致时计算，单位不同宁可返回 null，
  不做量级换算——换算出的「预期差」比没有更危险。
- **关键词扩充**：原表缺密歇根消费者信心与地区 PMI，导致回放时「过去 3 天」一条都进不来。
  新增 `Consumer Sentiment` / `Inflation Expectations` / `Chicago PMI` / `Philly Fed` / `Empire State`。

### 4f.16 研判的宏观分工（2026-11-25 立项，2026-11-30 改方案 A）
**分工原则**：判断来自观澜，美股站只回答「市场怎么响应」。
复述宏观判断必然漂移，且会与观澜原话冲突（同一判断出现两遍 = 同一数据算两份证据）。

- **观澜侧自动带入**（`renderMacroContext` fetch 同域 `judgment-card.json`）：
  本期判断、三层读数、数据状态、下个验证点、`validityNote`。失败则整块隐藏，不显示旧数据。
- **美股站手填**（`calls.macro_frame`）：只有 `new_info`（今日美股侧新数据）与
  `market_response`（美股如何响应）两项必填；`relevance` 可选；`snapshot_ref` 记录引用版本。
  `judgment` / `next_check` 若存在只报 warn，前端不再渲染（schema 4）。
- **`sameDay` 语义修正（2026-11-30）**：原来用 UTC 当天与 `card.dataAsOf` 比较，
  有两个问题——① UTC 不是北京（北京 00:00–08:00 误判）；② 美股站展示的是**上一交易日**快照，
  与观澜数据日按设计就不相等，结论恒为「非同日」。
  改为判断「观澜判断是否覆盖本页盘面」：`card.dataAsOf >= 快照 date` 才算可比。
- **市场侧参考行**（`#calls-body` 顶部，始终显示）：等权−市值、广度（含口径）、板块上涨数、
  HY OAS 20 日变化。写「美股响应」时先看这四个数，**但系统不代做归因**——
  它们只是客观读数，方向判断留给人工。
- **`relevance`（高/中/低/无关）防伪因果**：判断贴在顶部会被读成「今天行情由它解释」，
  允许写「无关」等于允许说「这条判断今天没被检验」。
- **不做的**：全自动「美股如何响应」。判断卡的 `hypotheses` 为空（只有描述性 `judgements`），
  机器没有可对照的命题；`invalidations` 带阈值但 `status` 为 null。
  要自动对照，得先让观澜产出「若 X 则 Y」形式的假设——这是上游的事，不是前端能补的。

### 4f.17 macro_frame 草稿工具（2026-11-25）
`scripts/draft_us_market_macro_frame.py` —— 把四行的填写成本压到「只写两句判断」。

**自动填三项**（不需要人做的部分）：
1. `snapshot_ref`：从观澜 `latest.json` 取 `asOf`、`confidence`、链接，并追加 `referenced_at`
   （引用时刻）。`as_of` 与 `referenced_at` 同时保留，回看时才能回答「当时能拿到哪一版」。
2. `new_info`：从快照自身的 `events.items` 汇总「过去 3 天已公布」的实际值，
   拼成事实素材（含预期与前值）。**素材不等于判断**，文本以 `TODO` 开头强制人工改写。
3. `cards` / `sig`：从目标日期的现有快照原样继承，避免手工重抄三张卡。

**不填的三项**：`judgment`、`market_response`、`next_check`——这是研究结论，机器给不出来。

**双保险**：草稿字段以 `TODO` 开头，`apply_us_market_calls.validate` 会拒绝含 `TODO` 的
`macro_frame` 字段，未改写就 apply 直接失败。

```bash
python scripts/draft_us_market_macro_frame.py --date 20261124
# 编辑 tmp/calls_20261124_draft.json，替换全部 TODO
# 重命名为 tmp/calls_20261124.json 后
python scripts/apply_us_market_calls.py --file tmp/calls_20261124.json --date 20261124
```

工具会先在终端打印观澜当期的 `mainConflict` 与 `summary` 摘要，作为写 `judgment` 的参考；
不把它写进文件，避免「观澜的结论」被当成「美股站的判断」。

### 4f.18 信用分层利差（2026-11-25）
- **`liquidity.credit.tiers`**：`bbb_aa_bp` / `ccc_bb_bp` + 各自 3 年分位 + 5 日变化 +
  四个级别水平（AA / BBB / BB / CCC）。回答「信用是整体走阔，还是质量利差在压缩」。
- **数据源**：ICE BofA 分级 OAS（FRED），日频，但**只有近 3 年滚动窗口**
  （实测起点 2023-11-27，约 784–792 个观测）。**不能验证 2002 年以来的历史极值**。
- **ID 易错**：`BAMLH0A1HYBB` 是 BB，`BAMLH0A2HYB` 是 Single-B。搞反会让
  「BB−B」变成「B−BB」，结论方向全错。正确结构应为 AA < BBB < BB < B < CCC。
- **同日对齐**（`spread_bp`）：只在两个级别同日都有值时相减。若各自取最新值，
  遇到一天的数据延迟就会造出并不存在的走阔/收窄。
- **与 PIMCO 图的差异（必须说明）**：那张图称「BBB vs AA 处于历史最紧」，但我们能取的
  3 年窗口显示 BBB−AA 从 29bp 走到 40bp（91.7 分位，偏高），方向相反。
  差异来自窗口（3 年 vs 2002 起）与口径（OAS vs 指数成分 spread）。
  **不要用本字段去支持「历史最紧」这类长周期结论。**
- 2026-11-23 实测：BBB−AA **40bp（3年 91.7 分位）**、CCC−BB **1168bp（3年 99.9 分位，5日 +54bp）**。
  CCC−BB 接近 3 年区间上沿（529–1173），是「低质量内部急剧恶化」的直接证据，
  与 HY OAS 整体 3.63% 的温和读数形成对照。
- **`tiers.hist`（2026-11-25 新增）**：CCC−BB 的全量日频序列（784 点，约 16KB），
  前端画「信用分层时间线」。单个数字看不出「从哪个月起变成单边上行」——
  实测形态：2025-01 低点 529bp → 2026-11 的 1168bp，**自低点 +639bp**，
  且 2026-09 起明显加速（985 → 1118 → 1168）。图上标低点与当前值，虚线为 3 年均值。
- 快照体积从此约 118KB 增至 135KB。若后续再加序列，应改成独立文件 + 前端二次请求，
  而不是继续塞进快照。
- **单券（如 ORCL）不做**：TRACE/彭博债券报价需授权，CDS 无免费日频源。
  用股价代理会把信用问题误读成股票问题。

### 4f.19 美债曲线改官方 XML 源（2026-12-04）
- **CSV 端点已死，XML 端点仍活**：`daily-treasury-rates.csv/{year}/all?type=...` 整体 404，
  但 `.../interest-rates/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value={year}`
  返回 200（年度 357KB / 月度 5.3KB）。实测 2026 年 231 个交易日，完整曲线。
- **实现**：`treasury_curve_xml()` 解析 Atom + `m:properties`，把 `BC_10YEAR` 映射成 `"10 Yr"`
  （与 CSV 键名一致，下游零改动）；`treasury_curve()` 优先 XML、失败回退 CSV。
- **顺带修一个潜伏 bug**：`curves_real[rd].get("10 YR")` 用了大写 R，而键是 `"10 Yr"`。
  大小写不匹配让 **`real10` / `breakeven10` / `factor_hist.real` 一直是 null**，
  与数据源无关——即便 CSV 可用时也没生效过。已改小写并加测试锁死（`test_tenor_keys_use_lowercase_r`）。
- 2026-12-03 实测：名义 10Y **5.08%**、2Y 4.86%、30Y 5.42%；实际 10Y **2.95%**、
  盈亏平衡 **2.13%**；s2s10 +0.22（未倒挂）；ACM 期限溢价 0.6505（12-02）。
  与 FRED shadow 的 5.07 差 1bp，两源一致。
- `rates_shadow` 保留不停：它是独立校验源，切换主源后仍用于发现单边异常。

### 4f.19b FW-001 闭环（2026-12-07 运维周报 P1）
审计指出「CSV 连续 404 + 历史缺数与回填 + 说明与数据不一致」。核对后分三类处理：

| 快照 | 当时状态 | 处理 | 理由 |
|---|---|---|---|
| 11-30 | 正常（曲线 11/30） | 不动 | — |
| 12-01 / 12-02 | `rates=null` | **回填**（curve 分别为 12/01、12/02） | 财政部 XML 一直有这两天数据，缺失是 CSV 端点失效所致，属**取数方式错误**而非源端无数据；回放按 as-of 截断，不含前视 |
| 12-03 | 已回填，但 notes 仍写「整体不可用」 | **删过时说明**，改为「经 XML 回填」 | 数据与说明矛盾，审计点名项 |
| 12-04 | 曲线停在 12/03 | **补说明**：源端未发布 | 截至 12-07 财政部 XML 仍无 12/04 曲线，属源端缺数，非采集失败 |

**一致性校验（可作为以后同类问题的验收脚本）**：逐日断言
① `rates.curve.date` == 快照日期（12-04 例外，需说明）；
② `valuation.real10` == `rates.real10`；
③ `notes` 不含已失效的失败说明。五个快照现全部通过。

**教训**：
- **回填必须同步改 notes**。数据修好而说明没改，比不修更糟——读者会按旧说明认为「不可用」。
- 自检脚本按关键词判断状态时，**新写的说明不要复述旧错误措辞**（本次新说明里写了「原『整体不可用』说明已移除」，
  直接被关键词检测判为 stale，只能改写）。
- 回填 12-01/02 用的是 `--date` 回放（每次约 5 分钟），只取 `rates` 与 `valuation.real10/erp_vs_real`，
  其余字段保留原快照，避免整份重写带来的无关漂移。

### 4f.21 AI 融资链四阶段（2026-12-09）
**来源**：《AI信贷：当六个钱包枯竭之后》（锦成盛昌老师）的资金链四阶段——
① 自有资金 → ② 发债/银行 → ③ 常规渠道用尽 → ④ 非标/私募信贷/表外。

文章最有价值的方法是**用 CDS 价格倒推隐含评级**（CoreWeave 正式 B+、隐含 CCC−；
NVDA 正式 AA、隐含 BBB−），但**单券 CDS 与债券价格没有免费日频源**（ICE/CMA 付费、
TRACE 需授权），所以本站只用公开数据做代理，不假装能算隐含评级。

**四个读数**（`liquidity.ai_funding`）：

| 读数 | 数据源 | 测什么 |
|---|---|---|
| CP 利差 | FRED `DCPF3M` − `DTB3` | 短端批发融资（云厂商/基建依赖） |
| LQD/IEF | ETF 比值（20 日变化） | IG 信用相对久期匹配国债，**价格先于 OAS 反应** |
| BKLN 距 MA200 | Yahoo | 杠杆贷款/私募信贷唯一的公开代理 |
| CRWV 60 日 | Yahoo | 新云尾部标的，**股权不是信用**，仅作温度计 |

**判定规则写死可复核**（`ai_funding_stage()`，纯函数、有测试）：
- ③ 常规渠道用尽 = CP 利差 > +10bp **且** HY OAS 20 日 > +25bp（"且"——系统性信号需两者同向）
- ④ 非标/尾部 = CCC−BB > 1100bp **或** CRWV 60 日 < −30%（"或"——本来就是局部现象）
- 缺值一律判 False，不猜。

**2026-12-07 实测**：CP 利差 **−2bp**（区间 −4~+39，处下沿）、HY OAS 20 日 +29bp、
CCC−BB **1147bp**、CRWV 60 日 **−45.9%** → **④ 已启动、③ 未到**。
即：新云与高收益尾部已经出事，系统性融资渠道还没被卡住——与文章"2027 年 hyperscaler
喊痛但毫发无伤、出事的是新云/SPV/私募信贷"的判断一致。

**不做的**：把 CRWV 加进个股池。`DISPERSION_POOL` 是 `fixed-v1-2026-11-20` 固定版本，
加标的会破坏跨日可比（z2 计数、横截面标准差）。它只作单独读数。

### 4f.20 AI 展示精简与催化周窗口（2026-12-04）
> 其中 AI 展示精简部分已于 2026-12-23 恢复为全量 19 只（见 4f.23），以下保留当时的取舍记录。
- **AI 展示**：`ai_tech.stocks` 由 19 只减为每主题 1 只（成员表首只即龙头：NVDA / MSFT / ANET），
  带 `lead: true`。**只精简展示，不改口径**——`themes` 的 d5/d20/up20_count 与 `DISPERSION_POOL`
  仍用全部成员，否则「AI 等权篮子」会退化成单只股票涨跌。换龙头只需调 `AI_THEMES` 成员顺序。
- **催化窗口**：由「未来两周滚动」改为「周六锚点的 7 天固定窗口」。
  前端按快照日期算 `back = (getDay()+1) % 7` 得到最近周六，窗口 `[周六, 周六+7)`；
  周六查看即刷新到下一周期，其余日期不变。窗口内已过事件保留但降透明度（opacity .45）。
  **配套**：`fetch_macro_events(7, past_days=7)`、`past_floor` 由前 3 天放宽到前 7 天——
  否则周五查看时窗口前半段（上周六至周三）根本不在 events 里。
- **静态文案纠错**：`bv-desc` 原写「默认 S&P100 近似口径」，与实际（19/27 份快照为 sp500
  全成分股）矛盾，改为「实际口径见下方数据口径行」；「未来两周」改「本周期」。

### 4f.22 W51 巡检核实：美股站无 P1/P2，唯一问题是时点参照系（2026-12-14）
W51 周报对美股站记「5/5 快照完整，相对 07:00 延迟 8–12 分钟」。逐条核实：

| 周报说法 | 核实结果 |
|---|---|
| 5/5 交易日快照存在 | ✅ 20261207–20261211 全在（142–149KB） |
| 未发现日期倒退 | ✅ 五个快照 `rates.curve.date` 与快照日 **5/5 一致** |
| FW-001（Treasury CSV 404）已关闭 | ✅ 改 XML 后曲线逐日到位，`real10` 有值（2.79–2.89） |
| 相对 07:00 延迟 8–12 分钟 | ⚠️ **参照系错**：任务书写的是 07:00 **启动采集**；实际提交 07:08/07:08/07:09/07:07/07:12，即**管线耗时 7–12 分钟** |

**结论**：不是执行延迟，是「调度时刻」被当成「交付时刻」。已把两者在任务书与本文档
开头分开写清，并给出巡检判据：以「07:00 准点启动 + 耗时 7–12 分钟」为准，
不要用「07:00 前是否已上线」。

**若要 07:00 前上线**：需把调度提前到 06:45–06:50。代价是美东收盘（北京 05:00）后仅
1h45m–2h，Yahoo 日线在极少数日子可能尚未定稿——这正是当前 07:00 起点偏保守的原因。
该改动涉及数据完整性取舍，**未擅自调整**。

其余与美股站相关的周报条目均不属本子站：FW-003（A股延迟）、MW-001/002/006/007/008（观澜）、
STD-002（Macro 注册表 7 项源）——本站的 SP500 广度、SOFR 等为独立采集，不受 Macro 注册表影响。

### 4f.23 AI 展示恢复全部 19 只，按主题分四节（2026-12-23）
12-04 精简为「每主题 1 只龙头」后，展示的龙头与主题等权读数方向打架——12-22 实测：
半导体等权 20 日 **+4.72%**，唯一展示的 NVDA 却是 **−18.25%**；云与软件等权 **+0.69%**，MSFT **−6.82%**。
主题内 20 日离散度 42–46pp（semis：AVGO +24.04 vs NVDA −18.25；cloud：PLTR +29.11 vs CRM −16.59），
单龙头会把「主题内部谁在涨」整块遮掉。

- `build_ai_stocks(series, spx20)`：输出 `AI_THEMES` 全部 **19 只**，`lead` 仍标每主题首只
  （NVDA / MSFT / ANET），仅作 ★ 龙头标注，**不再隐藏成员**；`themes` 等权与 `DISPERSION_POOL` 口径不变。
- 前端「七巨头 + AI 主线」改单表分四节：AI半导体 7 / AI云与软件 6 / AI基建与电力 6 /
  七巨头（非 AI 主线）5（AAPL / META / GOOGL / AMZN / TSLA）。节头显示该主题等权 5日、20日、
  20日上涨数与展示数；节内按 5 日降序。NVDA / MSFT 只在 AI 节出现一次，带「龙头」「七巨头」标签。
- 全量时 **24 行**（7 + 19 − 2 去重）；旧快照只有 3 只时自动降级为「展示 1/7 只」，不报错、不补数据。
- **2026-12-23 起的新快照生效**；20261222 及之前快照不回填（展示维持龙头 3 只）。

### 4f.24 AI 产业链景气跟踪（2026-12-23）
学习《AI年度回顾与展望：从狂欢到算账》（Anan / 培风客）框架，只把有免费源的部分数据化，
快照新增顶层 `ai_value_chain`，前端在 ③ AI 个股表下方新建区块（旧快照缺字段自动不显示）：

| 文章维度 | 落地字段 | 数据源 / 口径 |
|---|---|---|
| 需求与结构轮动（硬件→应用；网安独立强逻辑） | `rotation` | 硬件 = semis 7 + infra 6 等权；应用 = cloud 6 等权；网安 6 只等权（新增 CRWD/PANW/FTNT/ZS/TENB/QLYS）；差值 = 20 日涨跌相减（= RS20 差） |
| 成本 / 存储通胀（利润向上游集中） | `cost` | MU−SMH 20 日收益差（无免费 DRAM 现货价，只做代理） |
| 供给 / 云厂资本开支与 FCF 缺口 | `capex` | SEC XBRL companyconcept（10-Q/10-K）→ 单季拆解 → TTM：TTM Capex/同比、TTM CFO、TTM FCF、FCF 较上年（$bn）。5 家：MSFT/GOOGL/AMZN/META/ORCL；AMZN 的购置用 `PaymentsToAcquireProductiveAssets` |
| 估值压缩 | `drawdown` | ^SOX / SMH / NVDA 距 252 日高点回撤（只作价格代理，无前瞻 EPS） |
| 融资约束 | 引用 ④ `liquidity.ai_funding`（不重复存储） | CP 利差、CCC−BB、CRWV 60日、③/④ 阶段 |
| ARR / GPU 租金 / 前瞻 EPS / ROIC−WACC / 并网政策 | `gaps`（只标注，不造代理） | 无免费源 |

- 新增行情取数：`AI_CYBER` 6 只、`^SOX`；不改 `DISPERSION_POOL`（固定池）与 `WATCHLIST`。
- FCF 用「较上年变化 $bn」而非同比%：AMZN 由 +10.6bn 转 −46.9bn，百分比会算成 −542% 而失真。
- 季频解析规则：同财年起点累计值逐期相减；同区间取最新 filed；只接受 75–105 天单季段；
  缺季 TTM 返回 None，不拼 3 季凑数（`quarterly_from_facts` / `ttm_stats` / `fetch_cloud_capex`）。
- **EDGAR UA 实测**：github 域邮箱或带冒号的写法 403；`SEC_UA` 用 `...contact@example.com` 为 200。
  `http_get` 增加可选 `headers` 参数（不传沿用默认 UA）。
- 2026-12-23 回填 20261222（`revisions` 记 field_backfill）：硬件 20日 +8.18 / 应用 +0.69
  （差 −7.49pp，阶段上仍是硬件占优，不是文章说的「已转向应用」）；网安 20日 +28.47
  （相对应用 +27.78pp）；MU−SMH +12.91pp；云厂 TTM Capex 709.8bn（同比 +94.4%）、
  TTM FCF 18.2bn（较上年 −175.6bn，AMZN/ORCL 为负）；SOX 距 6/22 高点 −34.0%、NVDA −43.6%。
- 附带修 `fill_trailing_close`：次日盘前时 `currentTradingPeriod.regular` 已指向下一交易日，
  原 `rmt >= end` 判否会把上一交易日整根 K 线丢掉（2026-12-23 18:30 实测，12-22 全市场被丢）；
  改为 `rmt >= end or rmt_et.hour >= 16` 并加 1 条测试。**手动回填请避开北京 17:00–21:30（美股盘前）。**
- 新增 16 条 AI 产业链测试（另 asof 1 条）。

### 4f.25 回调观察与信号验证（快照 `pullback` 段，2026-12-24 新增）

由 `scripts/build_us_pullback_desk.py` 构建、在 `fetch_us_market_daily.py` `[6/6]` 阶段挂载（`checklist` 之后），
并在前端 `us-market/index.html` 第 **⑪ 回调观察与信号验证** 区块展示（原「每日研判」顺延为 ⑫）。
首日对 20261223 用 `scripts/attach_us_pullback_desk.py` 增量挂载（`revisions` 记 `kind=patch`，不改 `first/` 与 `calls`）。

**子块与数据源**：
- `valuation_dj`（①）：雪球蛋卷 `danjuanfunds.com/djapi/index_eva/dj?day=today` 取 `SP500` / `NDX` 的
  PE-TTM、`pe_percentile`（源端 10 年分位）、PB 及分位、ROE、股息率；周线 PE 曲线（`pe_history/{code}?day=all`，
  最近 260 点）与官方 30/50/70 分位参考线（`horizontal_lines`）。五档按分位（百分数 0–100）划分：
  `<10 极低 / 10–30 较低 / 30–70 适中 / 70–90 较高 / ≥90 极高`。
  **红线**：与 multpl 的 `valuation` 是两套口径，**不覆盖原字段、不混算分位、不拼同一曲线**；
  `erp_vs_real_dj = 100/PE_dj − rates.real10`（单位 pp），不与 multpl 的 `erp_vs_real` 混称。
  时间戳 `ts` 按北京时区（UTC+8）转日期，并强制过滤 `> trade_date` 的点。
- `put_call`（②）与 Put/Call 源日期修复：
  - 旧 `fetch_put_call()` 只正则抓数值、不读日期，导致 07:00（美东 18:00，CBOE 尚未更新收盘统计）拿到前一日值：
    20261215 重复 12-14 的 1.01、20261218 重复 12-17 的 0.73、20261222 记 0.76（实为 12-21 值，12-22 实为 0.89）。
    **已发布历史快照不追溯改写**；自 20261224 起 `liquidity.vol.put_call` 新增 `date`（页面 `selectedDate`）与 `stale`。
  - `pullback.put_call` 解析 HTML 表格（优先）或 RSC 转义 JSON + `selectedDate`，并用官方参数 `?dt=YYYY-MM-DD`
    补齐缺失交易日（**严格校验返回 `selectedDate == 请求 dt`**，不等则拒绝写入，绝不把别日塞进该日键）。
  - `hist` 以「日期→total」字典持久化续用（存最近 260 点）：源端滞后时重复值只更新其真实日期、**不会重复计入均线**。
  - 指标：`ma10`（最近 10 个真实日期观测均值，`ma10_as_of` 标截至日）、StockCharts 默认阈值 `0.80/0.95` 区间 `zone`
    （`极低区/常规区间/极高区/数据未齐`），以及近 `window_n` 个 MA 值的 P10/P90（`ref.p10/p90`；
    `window_n < 20` 时 P10/P90 留 `null`，满 252 个后按滚动 252 窗口）。
- `vol`（③）：`VXN` 用 CBOE `VXN_History.csv` 的 `CLOSE` 列（若 <1261 点退回 Yahoo `^VXN` 10y），`VIX` 同理；
  `pct5y` 为**前 1260 个交易日（不含当日）**中 `<= 当前值` 的比例；四档分界 VIX `20/25/30`、VXN `25/30/35`；
  `vxn_minus_vix` 仅在两者**同日**时计算，否则 `null`。
- `position`（⑦⑧⑨）：取 Yahoo `^GSPC` / `^NDX` **10 年日线**（截断 `<= trade_date`）本地计算：
  - `dd_52w_pct`：近 252 根（含当日）高点回撤幅度（%），正数表示距高点下跌百分比（须满 252 根，否则 `null`）；
  - `dd_sample_high_pct`：10 年样本窗口高点回撤（`sample_span` 标明起止日期，**不宣称历史最高价**）；
  - `ema200_d` / `ema200_w`：标准 EMA（前 N 根 SMA 作种子，`alpha=2/(N+1)`）；周线 EMA 中未完结周取当日最新收盘，
    具有逐日前缀不变性（无前视）；`bias_*_pct` 为乖离率（正=高于 EMA），信号条件里的 `below_*` 为下方幅度（`-bias`）；
  - `rsi14`：Wilder RSI(14)，`rsi_cross_up` 为「上穿」事件（昨日 `< level` 且今日 `>= level`），与「低于阈值」区分。
- `watch_rules`（⑪）：双条件 `>=` 同时达标（恐慌：分位 ≥90 且回撤 ≥10；深度恐慌：≥97 且 ≥20，深度两门槛均高于恐慌），
  SPX 配 VIX、NDX 配 VXN；任一输入缺失 → `status = "no_data"`（数据未齐，**不当作未触发**）。
- `signals` 与 `backtest`（方法论吸收）：
  - 条件库 `catalog` 14 项（无 CNN）；标记 `backtestable=true` 的 9 项有 10 年日频历史。默认组合 `default_combo`
    三选二（`mode="any", min=2`：VIX >30、VXN >35、回撤 ≥10%），与回测预设 `default_combo` 1:1 同源。
  - 三态 `met / unmet / no_data`：**任一启用条件为 `no_data` → 当日整体 `no_data`（暂停信号判定）**。
  - 回测窗口统一从 `signal_start`（预热 1260 日后首个交易日）起算（预热历史只用于算指标，不在窗口外产生信号）。
  - 触发去重：`no_data` 日跳过且不中断连续段，`unmet` 日结束连续段，连续 `met` 只计首日。
  - 收益：对 SPX / NDX 收盘价分别计算 21/63/126/252 交易日涨跌（不含分红、税费、成本）；**未满期计入 `pending_n`**，
    不进 `n / win_pct / avg_pct / median_pct`（`n + pending_n + invalid_n == n_triggers` 恒成立）。
  - 最大续跌 `max_dd_1y`：触发后 252 个交易日最低收盘相对入场收盘的跌幅幅度（%），只对满 252 日窗口样本统计（`max_dd_1y.n`）。
- 工程护栏（耗时与降级）：
  - 所有外部抓取并发执行且设硬超时（`fut.result(timeout=…)` + `shutdown(wait=False)`，不让挂死线程拖住主管线）；
    Put/Call `?dt` 补抓带 `pc_max_fetch`（日更默认 8）与 `pc_time_budget_sec`（默认 35s）预算，未完成部分下次增量续补。
  - 模块整体异常只写 notes 并令本段「—」，不阻塞主快照与发布；回放模式 `valuation_dj` 留空（防实时截面污染）。

## 5. 已知工程坑

0. **期货连续合约换月会污染相邻快照价差**：CL=F/GC=F 换月时，两日收盘价差会包含合约切换，不等于当日涨跌。
   判断当日涨跌**必须用 `market.cross[].d1`**（同一序列内部计算），不能用相邻快照的 price 相减。
   11-05 实例：GC=F 相邻快照 4129.1→4097.9 看似 −0.76%，实际 `d1=+0.61%`（与外部表格一致），差异来自换月。
1. **盘中运行口径**：Yahoo 当日 K 线为盘中未完成数据。自动调度 07:00（北京时间）跑拿到的才是完整收盘。手动 `--force` 重建盘中快照会覆盖收盘快照——**避免在美股开盘时段（北京时间 21:30–次日 05:00，夏令时）跑 --force**。
2. **ACM 文件 10MB**：每日下载一次，xlrd 解析秒级。若 NY Fed 改版 `.xls` 链接，先 curl 确认仍 200。
3. **FRED 维护期**（2026-10-21 曾全站 Site Maintenance，10-23 已恢复）：API 与 fredgraph.csv 同时不可用时，流动性模块整体降级为「—」并写 notes，属预期；恢复后自动回填。IORB 的观测日期**可能超前于 SOFR**：FRED 会把 IORB 预填到下一个交易日甚至跨周末（2026-11-01 查询时已存在 10-31/11-01/11-02 三期观测），
  与 SOFR 近 1–4 天不等。因 IORB 在两次 FOMC 之间恒定，`sofr_iorb_bp` 价差仍可用，但**引用时必须各自标注日期**，
  不得表述为「同日价差」；判定政策利率是否变动，看 IORB 是否跳变而非看日期。
4. **净流动性口径**：`WALCL(bn) − TGA(bn) − ON RRP(bn)`。WALCL/WTREGEN/WRESBAL 为百万美元 → /1000；RRPONTSYD 本身为十亿美元。净值单位十亿美元。
5. **风险偏好判读**：单看比值 5 日变化易受噪声影响，需与「成长−防御」风格差、HY OAS 20日变化、VIX 期限结构交叉验证；`state` 只是机械阈值（±0.3pp），不是结论。
   更关键的是**先做结构判别**：`rotation.state=risk-off` 与 `regime=structural-deai` 可以同时成立——前者说风格差，
   后者说抛压集中度。2026-10-22 实例：SPX −1.21%、RSP +0.73%、AI 链 −4.91%、非AI +0.97%，属结构性去AI，不是全面避险。
6. **Yahoo 限流**：逐 symbol 0.25s 间隔 + 单 symbol 失败隔离。若大面积失败，降并发/加间隔重跑。
7. **xlrd 依赖**：已 vendor 到 `scripts/vendor/`，零安装；不要 pip 装到全局。
8. **幂等退出会掩盖盘中快照**（2026-10-22 实测）：若某日快照已在**盘中**生成（如 23:16 北京时间 = 11:16 美东），
   次日 07:00 调度不带 `--force` 时会直接「已存在，幂等退出」，线上将长期停留在盘中价。
   判定方法：读快照 `generated_at`，若其落在美东盘口时段（北京 21:30–次日 05:00，夏令时），
   则在收盘后一次调度用 `--force` 重建；07:00 不在禁跑窗口内，安全。反例证据：重建后 SPX 7742.42→7757.17、债务 as_of 前移一日。
9. **CBOE 抓取**：CSV 端点返回 307 跳转（`_History.csv`），urllib/curl 需自动跟随；Put/Call 取自
   `https://www.cboe.com/us/options/market_statistics/daily/` 的 SSR HTML 内嵌 JSON（`TOTAL PUT/CALL RATIO\" value`），
   正则匹配窗口 60 字符。页面改版即失配——失败返回 None，前端显示「—」，**不要为此改口径或编造数值**。
10. **跨资产口径**：铜金比统一 ×1000 展示（原始比值约 0.0016，直接显示无意义）；USD/JPY 用 `JPY=X`（日元/美元，即 USDJPY）。
11. **git 发布**：快照提交**不要用 `data:` 前缀**——guard-data-publish 白名单只放行 `data/**`（仓库根 data 目录），`us-market/data/**` 不在其内会被拒（同 a-share 先例：其提交用 `a-share(每日快照):` 前缀，守门跳过非 data: 提交）。正确姿势：提交信息 `us-market: publish YYYYMMDD ...`，且只 add `us-market/data/**`；子站前端/主站改动走独立 `feat:` 提交；push 前必 `git pull --rebase origin main`。
12. **线上校验禁用 `/tmp` 中转**（2026-10-30 第三次踩到，已固化）：Git Bash 的 `/tmp` 与 Windows 原生 Python 解析的 `C:\tmp` 不是同一位置。
    `curl -o /tmp/x.json` 后用 python 读 `/tmp/x.json`，读到的可能是**本机历史遗留的旧文件**——2026-10-30 因此一度误判「CDN 缓存了 6 周前的 meta」（实际 `Last-Modified` 为当日、`Age` 10，响应正常）。
    正确姿势：`curl -o tmp_live_snap.json`（**仓内相对路径**）→ 解析比对 → `rm -f`，或直接把 curl 输出管道进 python stdin。
    若怀疑 CDN 陈旧，先看响应头 `Last-Modified / Age / x-proxy-cache`，不要凭 body 下结论。
13. **采集耗时可能显著拉长**：常态约 2.5 分钟；2026-10-30 实测 5m51s，慢在第 5c 步（广度/估值/事件日历），
    属外部站点响应慢而非挂死，日志停在该行时不要提前判失败或重启（重启会重复下载 ACM 10MB）。
14. **`structure.regime` 曾误判（2026-11-02 修）**：原实现用 `spread > 0.2`（等权相对抗跌）单独触发
    `structural-deai`，而该标签 desc 写的是「等权上涨 / 多数个股在涨」。2026-10-30 实例：RSP −0.79%、
    全成分股仅 45.3% 上涨，仍被判「结构性去AI」，与 §4b 规则 6 冲突。现改为纯函数
    `classify_regime()`：该标签要求等权**实际上涨**，等权下跌时按「AI 链/板块逆势」分流到
    `mixed-pullback` 或 `broad-riskoff`。回归用例见 `tests/test_us_market_regime.py`。
    **已发布的历史快照不重建**，故 20261030 仍带旧标签。
15. **广度默认口径已切全成分股（2026-11-02）**：默认 `sp500`（约 502 只，+65s），理由是 sp100 近似
    在「权重与广泛个股背离」的日子会给出反向信号（10-30：50.5% vs 45.3%）。维基失败时读
    `config/sp500_symbols.json` 缓存，无缓存才降级 sp100 并**改写标签**（原实现 `SP100_FALLBACK`
    未定义，维基失败会抛 NameError 导致整段广度显示「—」）。
16. **历史回放（`--date`）的边界**（2026-11-05 新增）：实现方式是**「每个取数出口按 as-of 截断」**，
    而不是重放当日请求。脚本内全部下游计算都以「序列末点」为当期（`ret_n` 取 `series[-1]`、
    均线/新高新低取 `closes[-n:]`、分位取 `pts[-1]`、VIX 期限结构比两条序列末点），所以截断后
    计算自然回到指定日，不需要改任何计算函数——这是唯一不会产生双份逻辑的实现方式。
    代价是**四类不可重建项**，一律留「—」并写入 `notes`，**不得**用今天的数值回填冒充当日：
    ① CBOE Put/Call 日度页只有当日读数 → `vol.put_call=null`；
    ② TreasuryDirect `upcoming` 是实时未来窗口 → 已发生（as-of 之前）的拍卖可能缺失；
    ③ 事件日历的「市场一致预期」是当日发布值，回放拿到的是当前接口值（可能已被修订）；
    ④ 财报日历若接口不保留历史，则当日财报缺失。
    回放模式研判固定落 `rules-v1` 规则版，刻意不写观点性判断——事后写研判必然带入前视信息。
    另：`--force` **不能**用来补历史日，它只重建「最新交易日」，会把缺的那天覆盖成最新一天的数据。
17. **FRED 三个 10Y 序列更新不同步**（2026-11-10 固化）：`T10YIE` 可比 `DFII10`/`DGS10` 早一个交易日发布
    （11-10 实测：T10YIE 已有 11-09 的 2.22，DFII10/DGS10 只到 11-06）。故 `inflation.latest` 必须取
    **三者共同最新日**（`align_rate_triplet()`），否则会拼出「跨日三件套」且恒等式不闭合。
    注意这**不是**缺数：`rates` 段的 `real10`/`breakeven10` 来自财政部曲线，当日即有值，两者差一个交易日属正常，
    按 §4b 规则 13 分别使用即可。
18. **`structure` 必须在 `build_breadth` 之后构建**（2026-11-10 起）：`classify_regime()` 上行分支用
    `adv_ratio` 裁决参与度，而 `adv_ratio` 来自 502 只成分股批量取数。原实现把 `build_structure(series)`
    放在 `[5b]` 之前，拿不到广度，导致 `narrow-rally` 沦为价差兜底。改动主流程顺序时不要把它挪回去。
19. **Nasdaq 日历可能整段 403，且脚本不写 notes**（2026-11-11 实测）：`api.nasdaq.com/api/calendar/{economicevents,earnings}`
    在 11-10 那一轮对 **未来 7 天全部日期** 返回 `HTTP Error 403: Forbidden`（不是单日偶发）。
    后果：`events.items` 只剩拍卖 + FOMC（当日 4 条），**宏观数据与财报连同市场一致预期一起消失**，
    但 `ok:true`、`notes` 仍只有离散度一条——§3 表格里「单日失败跳过并写 notes」的表述只对**部分日期**失败成立，
    整段失败不会留下任何标记。识别方法：`events.items` 突然降到个位数、且 `type` 只剩 `auction`/`fomc`。
    此时**不得**把缺失的事件当成「未来两周没有数据/没有财报」，也不得引用上一份快照的预期值而不标来源；
    研判里应显式声明事件侧降级，并只用当日快照内可核对的拍卖与 FOMC。
    2026-11-12 复查：同一接口连续第二日对 11-12～11-21 全部 403，`events` 仍为 4 条 → 该降级可持续数日，按常态处理。
20. **Yahoo 当日 `close=null` 会让整段数据静默退回前一日**（2026-11-11 数据，2026-11-12 修复）：
    2026-11-11 收盘后近 5 小时，Yahoo v8 chart 对 **全部 ETF 与个股** 仍返回当日空棒
    （`timestamp` 有、`close: null`、`meta.regularMarketPrice` 已是收盘价），而指数 `^GSPC` 已有当日收盘。
    旧实现 `if c is None: continue` 会把空棒丢掉，后果是**指数更新、板块/RSP/AI 链/502 只广度全部停在昨日**，
    而 `breadth.date` 仍按 `spx[-1]` 写成今天 —— 快照自洽性检查全过、`ok:true`、无 notes，属最危险的静默错数。
    识别方法：**同日板块 d1 与上一份快照逐项完全相同**，或 `structure.spy_d1` 与 `spx_d1` 相差超过 1pp
    （SPY/SPX 跟踪误差不可能这么大）。
    修复：`fill_trailing_close()` 在 ①`regularMarketPrice` 有值 ②该价与空棒同一美东交易日 ③
    `regularMarketTime ≥ currentTradingPeriod.regular.end`（无该字段则小时≥16）三项同时成立时回填最后一条，
    并打印 `[fill]` 日志；盘中运行不会触发。**回填值是 Yahoo 报价页的最后成交价，非交易所官方结算价**。
    配套：`build_breadth` 现在要求成分股末根日线 == `ref_date`，不符者计入 `stale` 并在 note 里写明——否则
    会拿「前一日涨跌」当当日涨跌。回归用例见 `tests/test_us_market_asof.py::TrailingCloseFillTests`。
    若日后 `[fill]` 日志大面积出现，说明该源已系统性滞后，应考虑换源而不是长期依赖回填。
21. **FRED 全系超时多半是「UA × 本机代理」而不是 FRED 故障**（2026-11-13 实测并修复）：
    07:00 那一轮 `api.stlouisfed.org` 的 **14 个序列全部** `TimeoutError / RemoteDisconnected`（3 次重试全废），
    采集从 3 分钟拖到 17 分钟，快照仍 `ok:true`、`notes` 只有离散度一条以外多出「流动性数量/通胀与实际利率不可用」两条，
    `funding/balances/credit` 全 null、`inflation` 整段 null。与此同时 `curl` 用**默认 UA** 0.5s 返回 200。
    对照实验定因：curl 加 `-A "Mozilla/5.0 … us-market-pipeline/1.0"` → `http=000`（schannel: server closed abruptly，7s 断连）；
    普通 `Mozilla/5.0` 亦失败；**去掉 UA 头 → 0.57s 200**。即本机代理（`HTTP(S)_PROXY=127.0.0.1:7890`）对
    带浏览器式 UA 的 FRED 请求整段断连，与 FRED 站点状态无关。
    修复：`http_get(..., ua=False)` → `http_json(url, ua=False)`，**仅 FRED 调用**不发 UA（FRED 是纯 JSON API，无副作用）；
    其余源（Yahoo/财政部/CBOE/维基/Nasdaq）继续带 UA，它们的 UA 是必需的反爬对策。
    识别口诀：**FRED 全系 warn + curl 正常 + 无 UA 正常 = UA/代理问题，不要重跑等待，也不要怀疑 FRED 维护**。
    副产品：`inflation` 整段 null 时前端第⑦板块直接空白，`notes` 只会说「FRED/Yahoo 序列不可用」，
    所以「`ok:true` + 退出码 0」完全不能作为可用判据，必须看 `inflation.latest.be10` 是否有值。
22. **Nasdaq 宏观事件日期可能整体后移一天**（2026-11-14 观察，根因未定）：
    `fetch_macro_events()` 把**查询日期**当成事件日期写入（`{"date": d}`），因此 API 侧的日期错位会直接进快照。
    2026-11-14 实测：查 `date=2026-11-13` 返回的是**周四**该发的失业金（初请 194K / 前值 191K），
    查 `date=2026-11-14` 返回的是**周五**该发的 PPI（0.4%/1.4%）与 Core PPI（0.3%/0.8%）与 YoY（6.6%/6.3%）——
    即快照把 PPI 标在了**周六**。周六不可能有 BLS 发布，故至少 PPI 条目存在 +1 天错位
    （是 API 的日期键、还是节假日改期，未逐一证实）。
    **处理纪律**：① 周末日期的宏观条目不得当「未来事件」引用，也不得写成催化剂；② 引用前用「该品种惯常发布日 + 星期几」交叉验证；
    ③ 同一事件被上一份快照标为未来、本份又标为未来且日期只推进一天时，先怀疑错位而不是「数据又来了」。
    该错位只影响 Nasdaq 来源的 `macro`/`earnings`；FOMC 来自美联储官网、拍卖来自 TreasuryDirect，不受影响
    （2026-12-09 决议与 Dec 8-9 会期在快照内自洽）。
23. **信号存档必须在研判写入后重建**（2026-11-21 实测并修复）：`fetch_us_market_daily.py` 在 `[6/6]` 调用
    `build_signal_log()`，此时 `calls` 还是 `--calls-mode fallback` 的 `rules-v1` 占位；
    `apply_us_market_calls.py` 随后把 `calls` 覆盖成人工研判，但**不会回头重建存档**。
    后果：`signal-log.json` 记的是规则版的 `cls`（实测 20261120 记成三条 `watch`，实际发布是
    reduce / watch / reduce，标题也是规则模板那句），而 §4f.10 的口径第 1 条明确要求
    「只用当时发布的 `cls`」——存档与发布不一致，benchmark 样本即被污染。
    修复：`apply_us_market_calls.py` 末尾重建 `signal-log.json` 并刷新 `dashboard-meta.signalStats`
    （保留 meta 的 `generatedAt`/`dates`，只换 `signalStats`）。管线顺序因此固定为
    **fetch → apply →（apply 内）signal-log → commit**，不要再把存档放回 fetch 阶段。
    附带说明：`first/` 冻结的是**机器快照**，同一次会话里 fetch 早于 apply，故 `first/<date>.json`
    的 `calls` 是 `rules-v1` 占位。它的用途是锁定「首次发布的数字」（11-18 WTI 修订反例），
    复盘 `cls` 请读主文件或 `signal-log.json`，不要读 `first/` 的 `calls`。
24. **拍卖段为空有两种含义，不要一律当抓取失败**（2026-11-26 观察）：`fetch_treasury_auctions()` 只保留
    `securityType ∈ {Note, Bond, TIPS}`，而 TreasuryDirect `upcoming` 在两次中长期拍卖之间的窗口里
    **可能只返回短期票据**（实测 2026-11-25：仅 3 只 Bill，12-03 发行）→ `events` 的 `auction` 类为 0 条，
    且**不会打印 `[warn]`**（那是异常分支）。
    区分方法：直接查 `https://www.treasurydirect.gov/TA_WS/securities/upcoming?format=json`，
    若返回体只有 `Bill` 则属正常窗口状态；返回体为空或请求报错才是抓取失败。
    影响：中长期供给（发行额）当天不可引用；上一份快照里的拍卖条目**已滚出窗口，不得再复述金额**。
    与坑位 19 的区别：19 是「只剩 auction/fomc」＝宏观日历整段 403；本条是「auction 归零、macro 正常」。
25. **单 symbol 失败的重取有代价，先看缺的是不是不可替代字段**（2026-12-01 实测）：该轮 Yahoo 随机失败
    2–3 个标的（`WinError 10054` 连接重置 / `SSL: UNEXPECTED_EOF`），两轮落在**不同**标的上——
    第一次缺 XLV（板块 + 离散度池 48/49）与 IEF（HYG/IEF 比值），重跑补齐这两项后却丢掉
    `^VIX` / `^VIX3M` / `^RUT`：`vol.term` 变 null（按口径禁止判期限结构）、`vix` 整段「—」、
    `shock` 恐慌模板失去输入——代价**远大于**缺一个板块 ETF。
    **取舍顺序**：VIX/VIX3M（不可替代，期限结构与恐慌模板的唯一输入）> ^RUT > 单板块 ETF > 比值标的（IEF）；
    只缺单板块或比值标的时直接发布并在汇报中声明，**不要为补一格整批重跑**。
    重跑前先 `cp snapshots/<date>.json tmp/snap_<date>_before.json`，两版对比后择优保留；
    回滚时须同步把 `snapshots/first/<date>.json` 与 `dashboard-meta.generatedAt` 对齐到所选版本的
    `generated_at`（`first/` 是发布口径，不能与主文件不同源），再跑 `apply_us_market_calls.py`。
    识别「是随机失败还是源站挂了」：`curl -s -m 25 -A "<UA>" <同一 URL>` 若 200 返回，属瞬时失败，可择机重取。
26. **财政部 CSV 整段 404 会让整个 `rates` 段为空，连带估值利差**（2026-12-01 实测，29 期中首例）：
    该轮 `daily-treasury-rates.csv` 的 **2025 与 2026 两份年度文件同时 404**（`HTTP 404`，body 是
    Treasury 的 404 页面，`Server: AmazonS3`、`X-Cache: Error from cloudfront`）；
    **加随机 query 绕过缓存仍 404**，说明是源站对象缺失，不是 CDN 陈旧，重跑不会自愈。
    对照：`TextView?...&field_tdr_date_value=2026` 页面仍 200，但表格由前端 JS 填充、**无内联数据**，
    `/pages/xml?data=daily_treasury_yield_curve` 同样 404——**没有第二条官方日频通道可顶**。
    **后果范围比「美债篇 B2/B3 显示「—」」更大**：`build_rates()` 失败使 `rates` 整段为 null，而
    `valuation` 的 `real10` / `erp_vs_real` 取自 `rates_block["real10"]`，因此**估值利差也变 null**；
    ACM 期限溢价在 `else` 分支内取数，一并缺失。`notes` 只有三条中文字面，不会单独提示估值侧连带。
    **处理纪律**：
    ① 当日快照照常发布（市场/板块/广度/流动性/估值PE/事件均不受影响），研判的利率卡须**显式声明
       当日 10Y / 实际利率 / 20Y−30Y 一律不引用**，不得用 `inflation.latest`（滞后一日）冒充当日读数；
    ② **不得**用 FRED `DGS*` / `DFII*` 临时拼一条曲线补进快照——`hist_10y`、`factor_hist` 会与
       财政部口径不同源，违反 §4b 规则 13 的单一口径；
    ③ **不得**为这一天单独 `--force` 重建：重建会把交易日刷成最新一天（§6 说明），且要重跑 apply；
       次日正常采集时年度 CSV 若已恢复，12-01 会自动进入 `hist_10y`，只有当日快照缺这一段；
    ④ 恢复判据：`curl -sS -o /dev/null -w "%{http_code}"` 对 **2025 与 2026 两份**都 200。
       只 2026 恢复而 2025 仍 404 时，`curve_1y` 会退回「—」，需在汇报里单列。
    ⑤ **可持续数日，按常态处理**（2026-12-02 连续第二日，30 期实测）：该轮仍是两份年度文件同时 404、
       响应头同（AmazonS3 / CloudFront error），重跑无益；当日 `notes` 5 条（3 条 404 + 离散度 + 估值 reader），
       `rates=null`、`valuation.real10` 与 `erp_vs_real` 均 null。
       **连续两日即按 12-01 研判里承诺的「升级为管线故障上报」处理**：汇报单列，不补估算值、不拼 FRED 曲线。
       替代读数的正确写法是「FRED 口径 as of 前一交易日」并列 +13bp/+10bp/+3bp 的日变动与闭合校验，
       且**不据此做当日阈值判定**（12-02 实际：10Y 5.06% / 实际 2.88%，距 5.10 / 2.90 仅 4bp / 2bp，仍未判定）。
    ⑥ **2026-12-03 探测已改写诊断：这不是「单一年度对象缺失」，而是整个导出端点不可用**。
       矩阵（curl 只看状态码，避免把 404 页当数据）：`daily-treasury-rates.csv` 逐年 2022/2023/2024/2025/2026
       **全部 404 且响应体同为 57457 字节的通用 404 页**；换 `type` 为 `daily_treasury_real_yield_curve`、
       `daily_treasury_bill_rates` 同样 404；月度形态 `.../csv/all/202612`、`.../pages/xml`、加 `page=0`
       **全部 404**。对照项 `api.fiscaldata.treasury.gov` 返回 200、`TextView` 页面返回 200 →
       **站点与网络正常，是导出路径整体失效**，不是代理问题、也不是某一年的对象缺失。
       两种假设未区分：① Treasury 迁移/下线 CSV 导出；② 该路径的路由规则损坏。
       区分方法只有「等到官方发布新路径」或「按 ① 主动迁移」。
       **处置纪律**：不逐日反复重试（三轮探测已排除瞬时故障）；不在未获指令时切换主源
       （改源会让 `hist_10y` / 因子序列出现口径断点，且与 §4b 规则 13 的单一口径冲突，
       需要一次性迁移方案而非临时补丁）；`rates=null` 按 ⑤ 的写法处置，逐日汇报单列。
    ⑦ **持续时长（2026-12-04 复核）**：至本轮已累计 **三个快照日 `rates=null`**（20261201 / 20261202 / 20261203），
       每轮均为两份年度 CSV 同时 404、响应头同（AmazonS3 + CloudFront error），无衰减迹象。
       影子序列（`rates_shadow`）在此期间稳定给出滞后一日的完整曲线（12-02：10Y 5.07 / 实际 2.91 / 盈亏平衡 2.16，闭合），
       **但按纪律不进任何阈值判定**——研判里只能写成「FRED 口径 as of 前一交易日」，并明确「不据此判定」。
       注意一个易犯的越界：影子实际利率 2.91% 已越过 2.90% 的确认线，此时若直接据影子把卡片改成 reduce，
       等于用滞后序列冒充当日读数；正确做法是维持 watch 并写明「恢复当日按现值即触发」，把裁决留给一次真曲线复核。
    ⑧ **恢复（2026-12-05 实测）**：快照 20261204 起 CSV 端点恢复，2025 与 2026 两份年度文件同时 200、XML 亦 200，
       共 **三个快照日 `rates=null`**（20261201–20261203），第四日自愈。研判按 ⑦ 的承诺在恢复当日兑现（实际 2.95% ≥2.90 → reduce）。
       **新增一条日期纪律**：曲线日通常**滞后快照一天**——20261204 快照的 `rates.curve.date` 为 `12/03/2026`，
       因财政部当日曲线在本次运行时刻（北京 07:05 = 美东 18:05）尚未发布。写利率卡时须同时给出
       「曲线 as of 日期」与「指数收盘日」，**不得**把滞后一天的曲线当作与指数同日读数；`rates.real10` 与
       `structure.spx_d1` 因此天然差一日，此差异属设计而非降级。校验 `rates_shadow.diff_vs_rates_bp` 三项
       全 0bp 即确认两源一致、可直接引用主源。

27. **信用分层把 Single-A 当成了 AA（2026-11-25 引入，8 期受影响，2026-12-03 修正）**：
    `tier_ids["AA"]` 原写 `BAMLC0A3CA`，而 FRED 标题实为 **ICE BofA Single-A**；IG 分层的正确 ID 是
    AAA=`BAMLC0A1CAAA` / AA=`BAMLC0A2CAA` / A=`BAMLC0A3CA` / BBB=`BAMLC0A4CBBB`。
    后果分两层：
    ① 水平错：`levels.AA` 显示 0.79（实为 A 级），真 AA 为 0.68；`bbb_aa_bp` 41bp 实为 BBB−A，
       真 BBB−AA 为 52bp。
    ② **分位方向反转（本坑最值钱的一条）**：BBB−A 为 41bp / **94.1 分位**（看似质量利差极宽、
       「信用内部恶化」），BBB−AA 为 52bp / **28.5 分位**（实际偏窄）。根因是 A−AA 段被压到 11bp
       （3 年 13.2 分位）——差值口径换了哪一档，结论可以完全相反。
    **纪律**：引用分层差值前先确认序列 ID 的官方标题（`fred.stlouisfed.org/series/<id>` 的 `<title>`），
    不要凭字母猜；`spread_bp` 只保证同日对齐，不保证档位正确。
    修正方式：改 `DEFAULT_TIER_IDS`，**不重写历史快照**（`first/` 冻结副本保留原始版），
    只在 `tiers.note` 与 `revisions` 里写明断点；跨 12-03 比较 BBB−AA 时必须认这 +11bp 的口径跳变。
    逻辑已抽成 `build_credit_tiers()`，主流程与回填脚本共用，避免两处分叉。

28. **`rates_shadow` 并行期与切换判据（2026-12-03 起的 C 方案）**：
    财政部 CSV 导出端点在 12-01~12-03 持续整体失效，故先并行 FRED 口径、不改主源。
    - 落库：采集脚本每次都会写 `rates_shadow`（两次 fredgraph 请求：11 个名义期限 + `DFII10/T10YIE`）。
      **13 条 id 一次请求时 fredgraph 会静默丢掉最后一列**（返回 12 列、无报错），所以必须拆两次。
    - 回填：`scripts/refresh_rates_shadow.py --date YYYYMMDD --compare YYYYMMDD --reason "..."`
      只调 FRED，只改 `rates_shadow` 与 `liquidity.credit.tiers`，其余字段有断言保护；
      追加一条 `revisions`（kind=patch），**不动 `snapshots/first/`**；`--compare` 会打印两源差值统计。
    - 切换判据（三条同时满足才切）：① 影子连续 ≥3 个交易日有值且 `curve_date` 等于该快照交易日；
      ② 与财政部重叠期差值 ≤1bp（12-03 已满足：0bp）；③ 切换需一次性重写 `hist_10y` / `hist_2y` /
      `factor_hist` 并为来源变更写 note，不做逐日混源。
    - 切换后 `rates_shadow` 保留至少 2 周做反向校验，再决定是否移除。

29. **流动性卡的 over 条件：单点水平 → 三取二（2026-12-03 定规）**：
    成因：11-25→12-01 的 HY OAS 收窄 26bp，同期 HY **有效收益率只降 3bp**（8.45%→8.42%），
    隐含基准升 23bp；单看 12-01 是 OAS −9bp、HY 收益率 +4bp、基准 +13bp。
    **利差是被无风险利率上行挤下来的，企业融资成本没降**——若按「HY OAS≤3.50 即转 over」，
    会在国债收益率上行、信用补偿被压薄的位置发出进攻信号，方向恰好相反。
    另两条事实：3.50 在 2026 年 241 个观测里有 232 天（96%）在其下方，3 年分位 91.8（偏宽位置）；
    近 3 年日变动标准差 7.0bp，1bp 的距离只有 0.14σ，不构成信号。
    **规则**：转 over 需三取二 —— ① HY OAS 连续 2 个观测 ≤3.50%；② HY OAS 20 日变化 ≤0；
    ③ CCC−BB ≤1100bp。判「信用改善」的最低要求是 **OAS 与 HY 有效收益率同向下降**（信用债自身价格上涨），
    而非只看到利差走窄。

30. **`--force` 重建把「未来」写进历史时点（2026-12-07 实际发生，2026-12-08 加硬校验）**：
    - 事实：2026-12-07 16:42（北京）为给 `market.cross` 增加 COMEX 铜（源仓 `caa466c`）重建了 **20261204**。
      当时 12-04 确为最近交易日（12-07 美股尚未收盘），所以「只重建最新交易日」这条直觉并不成立——
      **真正的破口是实时路径 `AS_OF` 为空、`as_of_truncate` 原样放行**，于是个别标的最末日线已到 12-07
      （`^VIX`、`CL=F` 等在下一时段开盘后即生成新 bar），末点被下游当作当期。
    - 逐字段 diff（`first/20261204.json` vs 重建后主文件）实测被换掉：`vol` 的 `vix` 21.67→**22.21** 且
      `vix_date` 变 **2026-12-07**、`vix3m` 22.54→20.31 且改由 FRED `VXVCLS`、`term` −0.87→**null**、
      `put_call` 0.80→0.91；**`oil` 整段换成 12-07 盘中值**（WTI 83.07→84.53、`as_of` 12-07）并连带
      `inflation.latest` 的 wti/gold；**`events.items` 40 条→4 条**；`market.cross` 4 项→5 项；breadth 500/502→502/502。
      即该文件变成「12-04 的指数/广度/利率 + 12-07 盘中的商品与波动率」混合体——比 §4f.3 的
      「覆盖 calls」严重一个量级，属前视污染。
    - 连带影响（**此条曾被误判，记录下来避免再犯**）：`build_us_market_signal_log.py` 的记录级 `cls`
      **只取结构卡**（`"cls": struct.get("cls")`），所以 20261204 的 `利率: reduce` 丢失**不影响**
      `stats.by_cls.reduce`（T+1 n 前后都是 14）；受损的只有 `cls_by_tag` 这个「当时发布了什么」的指纹。
      事故后曾汇报「reduce 组少 1 条样本」，是错的。
    - 代码护栏（同日落地，`tests/test_us_market_force_guard.py` 9 例锁定）：
      ① `force_block_reason()`：目标之后已存在更新快照 → FATAL；`--force` 与 `--date` 回放（含休市回退）互斥；
         显式 `--date` 时在**联网前**预检，避免白等一遍全量下载。
      ② `drop_future_bars()`：任何标的最末日线 > 美东交易日 → 按交易日截断后再计算，`notes` 留「前视防护」痕。
      ③ 覆盖同日既有快照时打 warn + `notes` 记「人工研判会被规则版覆盖，须重 apply」。
      ④ `events_drop_note()`：本期 `events.items` 不足上一份的一半（且上一份 ≥10 条）时，
         打 `[warn]` 并写 `notes`「事件日历降级」。**软告警、不阻塞发布**——事件少不等于数据错，
         但本期事件密度不能按往期解读；基线 <10 条（节前/窗口刚滚动）不判降级。
         实测：20261207 34 条 vs 20261204 40 条不误报，合成 4 vs 40 正确触发。
    - 修复路径（已验证）：`first/20261204.json` 覆盖主文件 → `apply_us_market_calls.py --date 20261204`
      → 重建 `signal-log.json`；线上 `content_equal True`、`cls_by_tag` 复原、`generated_at` 回到首发时刻。
      代价：12-04 的 `cross` 回到 4 项（无 COPPER）；历史日不追补外盘字段。
    - 纪律：**判定「重建只动了 X」必须先做 `first/` 与主文件的逐字段 diff**，不能只信报错或他人描述；
      商品/波动率/外盘标的的「提前一日 bar」是常态风险，任何按末点取当期的写法都要先截断。


## 5b. 无人值守方案与「API Key」边界（2026-10-25 核实）

**平台事实**（来源：WorkBuddy 文档「定时任务」「企业智能体」）：
- 定时任务分 **本地 / 项目 / 云端** 三种来源；**本地任务在本机客户端执行，关闭电脑或退出客户端会中断/错过**；失败记录会标注「电脑离线导致错过执行时间」。
- **云端定时任务在云端沙箱执行，电脑关机也在跑**，但**无法访问本机文件**，提示词不能引用本地路径。
- 个人版不对外提供模型 API Key；只有**企业智能体（CloudAgent）**通过企业后台「接入 → 开发集成-API 集成」提供**企业 API Key**（ACP/SSE），需企业坐席。

**三条路线**：

| 路线 | 是否需要模型 Key | 离线可跑 | 代价 |
|------|------------------|----------|------|
| A. GitHub Actions 只跑管线（推荐） | ❌ 不需要 | ✅ | 研判为规则版；观点性判断需在线时覆盖 |
| B. Actions 调第三方模型（DeepSeek/OpenAI） | ✅ 需自备 Key（存 GH Secrets） | ✅ | 按 token 计费；研判质量接近 LLM 版 |
| C. 迁入企业智能体 + 企业 API Key | ✅ 企业坐席 | ✅ | 需企业账号；仍要解决 git clone/push 凭据 |

**已实现的兜底**：`fetch_us_market_daily.py --calls-mode fallback`（默认）在 `calls` 为空时用**规则模板**生成 3 条研判 + 1 条总结，
`generated_by="rules-v1"`，前端会标注「规则模板自动生成」。LLM 版通过 `apply_us_market_calls.py` 覆盖后该标注自动消失。
规则版只陈述快照数字与阈值，不给出观点性结论——这是刻意的边界。

**决策（2026-10-25）**：继续用 WorkBuddy 本地自动化；GitHub Actions 仅作备选，暂不启用。

**本地运行清单（运维必查）**：
1. 客户端常驻：关闭窗口会最小化到托盘（不动进程）；**托盘退出 / 任务管理器结束 → 当日不执行**。
2. 开机自启：当前 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` **无** WorkBuddy 条目，
   添加命令（用户级、可回滚）：`reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v WorkBuddy /t REG_SZ /d "D:\Workbuddy\WorkBuddy.exe" /f`；
   删除：`reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v WorkBuddy /f`。
3. 电源计划：接通电源时设为**从不睡眠**（睡眠期间不触发；唤醒后不补跑）。
4. 漏跑处理：平台不补跑。次日 07:00 自动抓**最新交易日**，被跳过的那几天不会自动补出快照。
   补历史日（≤30 天）用 `--date YYYYMMDD`（2026-11-05 起，见 §6），**不要**用 `--force` 顶替：
   `--force` 只重建「最新交易日」，会把缺的那天覆盖成最新一天的数据，造成日期错配。
   回放不可重建的四类字段见 §5 坑位 16。
5. 判断是否漏跑：看 `data/dashboard-meta.json` 的 `dates[0]` 是否等于最近一个美股交易日。

## 6. 手工发布等价命令

```bash
cd "C:/Users/29266/WorkBuddy/已有网站优化/trading-system-fresh" && \
"C:/Users/29266/.workbuddy/binaries/python/versions/3.13.12/python.exe" scripts/fetch_us_market_daily.py && \
"C:/Users/29266/.workbuddy/binaries/python/versions/3.13.12/python.exe" scripts/apply_us_market_calls.py --file tmp/calls_<YYYYMMDD>.json --date <YYYYMMDD>
cd "C:/Users/29266/WorkBuddy/已有网站优化/futures-workstation-deploy2" && \
git add us-market/data && \
git commit -m "us-market: publish <YYYYMMDD> 美股美债快照" && \
git pull --rebase origin main && \
git push origin main
```

> 顺序要点（2026-10-23 实测）：脚本刚写完数据时工作区是脏的，**先 `pull --rebase` 会 exit 128 被拒**。
> 必须先 `add` + `commit` 落盘，再 `pull --rebase`（可把提交 rebase 到远端并行提交之上），最后 push。

补历史日（例：补 2026-11-03）：

```bash
cd "C:/Users/29266/WorkBuddy/已有网站优化/trading-system-fresh" && \
"…/python.exe" scripts/fetch_us_market_daily.py --date 20261103
# 产物写入 snapshots/20261103.json，meta.dates 自动按倒序重排（dates[0] 仍是最新交易日）
```

回放产物的 `notes` 必含「历史回放（--date …）」一条；`vol.put_call` 为 `null` 属预期，
**不要**为了「看起来完整」手工补值。

## 7. 验收清单

- [ ] 快照 JSON 全部核心字段非 null（或为已知「—」项且有 notes 标注）
- [ ] `breadth.universe_key == "sp500"`；若为 `sp100`，必须确认是降级（notes/日志有 `[warn]`），不得当成全成分股引用
- [ ] `breadth.date` 必须等于 `snapshot.date`；不等即为取数滞后（§5 坑位 20），不得发布
- [ ] `structure.spy_d1` 与 `spx_d1` 差值应 ≤1pp；超出即怀疑其中一个用了前一日收盘
- [ ] `structure.regime` 与广度读数不矛盾：`adv_ratio ≥ 60%` 时不应出现 `narrow-rally`（抱团要求少数个股上涨）
- [ ] `inflation.latest` 的 `be10 + real10 == nom10`（容差 0.01），且 `rates_as_of` 与 `rate_dates` 自洽
- [ ] `inflation.latest.be10` 非 null、`liquidity.balances` 非 null；`notes` 不含「流动性数量（净流动性）」「资金价格」「通胀与实际利率」
      三类降级文案——命中即 FRED 取数失败（§5 坑位 21），必须修因后用 `--force` 重建，不得直接发布
- [ ] `events.items` 的 `type` 不只含 `auction`/`fomc`；若只有这两类，判为日历降级（§5 坑位 19），须在汇报中单列
- [ ] `etf_ratios.rows` 为 9 条且 `missing` 为空（或有 notes 说明）；`z60=null` 的行必须标「样本不足」
- [ ] `oil.inventories` 为 4/4；`oil.verdict.code` 非 `mixed` 时须与 `oil.scenarios` 分数自洽；`oil.gaps` 非空
- [ ] 回放快照：`notes` 含「历史回放」、`snapshot.date` 等于目标交易日（或回退后的交易日）、`vol.put_call` 为 `null`
- [ ] `signal-log.json` 末条 `date` == `snapshot.date`，且其 `cls`/`headline` 与快照 `calls.cards` 一致
      （不一致即 §5 坑位 23：存档建在研判写入之前，须重跑 `apply_us_market_calls.py`）
- [ ] 本地 `python -m http.server` 预览：charts ≥ 6 渲染、无空白模块、红涨绿跌
- [ ] 线上 `us-market/data/dashboard-meta.json` latestDate = 美东最近交易日
- [ ] `data:` 提交 CI（guard-data-publish）success
- [ ] 新快照含 `pullback` 段：`valuation_dj` 各读数 `date ≤ date_display`（为 null 须 notes 有降级说明）；
      `put_call.ma10` 非 null（或 `n_days ≥ 10`），`put_call.source_date ≤ date_display`，`stale` 与日期差一致；
      `signals.current` 各 `no_data` 项 `value` 为 null、`met/unmet` 项 `value` 非 null；前端 ⑪ 区块可正常渲染（旧快照无 `pullback` 时显示提示而不报错）
