# 富途 MCP 对「美股与美债仪表盘」的数据覆盖评估

> 实测：2026-11-02 17:55–18:20（北京时间），基准快照 `us-market/data/snapshots/20261030.json`
> 目的：判断富途 connector 能否替代 `scripts/fetch_us_market_daily.py`，或作为其补充
> 关联：`docs/us-market-data-pipeline-handoff.md` §3c（外部数据源评估）、§4b（口径纪律）

---

## 0. 结论

| 判断 | 内容 |
|------|------|
| **行情层可完全替代** | 指数 / ETF / 个股 / 日线 K 线 / 波动率指数，逐点核对与快照一致到小数点后两位 |
| **可带来 3 个真实升级** | ① 全成分股涨跌家数（1 次调用）② 指数 PE 日频 10 年分位 ③ VIX/VIX3M/VVIX/SKEW 同日同源 |
| **不可替代** | FRED 全系（资金价格/准备金/TGA/RRP/HY OAS/实际利率/盈亏平衡/CPI）、财政部全期限曲线、ACM 期限溢价、MOVE、DXY、拍卖日历、财报日历、Put/Call |
| **架构上不能进 07:00 脚本** | MCP 走**远端 OpenD**（本机 `192.168.31.125 → 123.249.42.199:11111` ESTABLISHED），本机未装 `futu` SDK，只能由 agent 在会话内调用，无法被 Python 管线直接消费 |

**一句话**：富途能把「行情 + 广度 + 波动率 + 指数估值」这一半做得更准更快，但「美债 + 流动性 + 事件」这一半仍是空的；定位应是**校验/增强层**，不是替代品。

---

## 1. 逐点核对（2026-10-30 收盘）

| 字段 | 管线值 | 富途值 | 差异 | 判定 |
|------|--------|--------|------|------|
| SPX 收盘 | 7580.07 | 7580.07 | 0 | ✅ 一致 |
| SPX d1 / d5 / d20 / d60 | −1.82 / −0.57 / −1.85 / −1.68 | −1.82 / −0.57 / −1.85 / −1.68 | 0 | ✅ K 线可完整复现 |
| IXIC / NDX / DJI | 25437.0 / 28384.85 / 51770.31 | 25436.9986 / 28384.8452 / 51770.31 | 0 | ✅ |
| VIX / VIX3M | 19.42 / 20.78 | 19.42 / 20.78（同为 10-30） | 0 | ✅ 同日，可直接算期限结构 |
| VVIX / SKEW | 106.43 / 149.76 | 106.43 / 149.76 | 0 | ✅ 免去 CBOE CSV 抓取 |
| XLK / XLE / XLP | 179.51 (−4.89) / 70.02 (+1.91) / 89.42 (+1.41) | 同 | 0 | ✅ 11 板块全覆盖 |
| 10Y 收益率 | 4.94 | `US..TNX` 49.29 → 4.929 | −0.011pp | ✅ 可校验 |
| 5Y / 30Y 收益率 | 4.71 / 5.31 | `US..FVX` 4.721 / `US..TYX` 5.309 | +0.011 / −0.001pp | ✅ 可校验 |
| 3M 收益率 | 4.16 | `US..IRX` 39.73 → 3.973 | **−0.187pp** | ⚠️ 口径不同（13 周贴现率 ≠ 票息等价），**不可替换** |
| 广度 adv/dec | 48/47（S&P100 近似，95 只） | **228/275（全成分股 503 只）** | adv_ratio 50.5% vs **45.3%** | ⚠️ 口径升级，见 §5 |
| 标普 500 PE | 25.86（multpl，月度） | 24.628（`US..SPX`，日频，10Y 分位 56.19%） | **−1.23 点** | ⚠️ 定义不同，不可混用 |

---

## 2. 覆盖矩阵

| 快照模块 | 富途覆盖 | 说明 |
|----------|----------|------|
| `market.indices` | ✅ 100% | `US..SPX/DJI/IXIC/NDX/RUT/SOX`；多周期涨跌幅由 K 线自算，已核对 |
| `market.cross` | ⚠️ 部分 | VIX ✅、黄金/原油 ✅（期货主连，非前月结算）、**DXY ❌**（可用 `US.UUP`/`FX.EURUSD` 代理） |
| `sectors` | ✅ 100% | 11 只 SPDR 全部命中，读数与快照完全一致 |
| `ai_tech` | ✅ 100% | Mag7 与 19 只 AI 链个股 + 主题篮子可算 |
| `liquidity.funding` | ❌ 0% | SOFR / EFFR / IORB 无接口 |
| `liquidity.balances` | ❌ 0% | WALCL / TGA / RRP / 准备金无接口 |
| `liquidity.credit` | ❌ 0% | HY OAS 无接口（仅有 HYG 价格，可做比值不可做利差） |
| `liquidity.vol` | ⚠️ 大部分 | VIX/VIX3M/VVIX/SKEW ✅；**MOVE ❌**（`US..MOVE` invalid）、**Put/Call ❌** |
| `structure` | ✅ 100% | RSP/SPY/AI 链/观察池 18 只 ETF 全部可取 |
| `breadth` | ⚠️ 一半 | 涨跌家数 ✅（且是全成分股）；`pct_above_20/50/200`、52 周新高新低 ❌ |
| `valuation` | ⚠️ 一半 | 指数 PE + 10Y 分位 ✅；`real10`（TIPS）❌ → ERP 算不出 |
| `events` | ⚠️ 部分 | 宏观数据含一致预期 ✅；FOMC 决策 ✅（混在讲话里需过滤）；**拍卖 ❌、财报日历 ❌** |
| `rates.curve` | ⚠️ 4/13 | 3M/5Y/10Y/30Y 四点；1M–1Y、2Y/3Y/7Y、20Y ❌ |
| `rates.real10/breakeven/term_premium10` | ❌ 0% | 无 TIPS、无 ACM |
| `rates.hist_10y` | ✅ | `US..TNX` K 线可取长历史；`hist_2y` ❌ |

---

## 3. 三个可直接落地的升级

### 3.1 广度升级为全成分股（1 次调用）

`quote_market_snapshot(["US..SPX"])` 直接返回：

```
index_raise_count: 228   index_fall_count: 275   index_equal_count: 0
```

- 覆盖 503 只（当前 S&P500 成分股），口径优于默认 S&P100 近似，且**不需要** 80 秒抓 500 只日线
- 实测 10-30：全成分股 adv_ratio **45.3%**，S&P100 近似 **50.5%** —— 近似口径高估宽度 5.2pp
- 该字段是「当日涨跌家数」，仍**不含**均线广度与 52 周新高新低，不能整段替换 `breadth`
- **落地方式（2026-11-02 已实施）**：不引入第二个写入方，直接让管线默认口径切到 `sp500`
  （`BREADTH_UNIVERSE` 默认值 + 维基失败读 `config/sp500_symbols.json` 缓存），
  富途家数只作事后交叉校验（`scripts/check_us_market_futu.py`），避免两个 agent 抢写同一快照

### 3.2 指数估值从月度升级为日频

`quote_valuation_detail("US..SPX", valuation_type=1, interval_type=7)`：

```
current_value 24.628   valuation_percentile 56.19
average_value 24.013   avg+1σ 28.957   avg−1σ 19.07
historical_items 2511 条（2016-11-03 ~ 2026-10-30 逐日）
```

- 对比 multpl：PE 25.86 / 分位 62.0%（月度、可能带 † 估算标记）
- **差 1.23 点、5.8 个分位**——两者对「盈利」的定义不同（Futu 指数口径 vs multpl 汇总口径），
  引用时必须标注来源，**禁止混用或取平均**
- 价值：把 `pe_pct10y` 从月度升级到日频，且自带 ±1σ 带，可直接做「估值只作约束」的量化阈值

### 3.3 波动率同日同源（消除 handoff §4b.1 的老坑）

一次 `quote_stock_quote(["US..VIX","US..VIX3M","US..VVIX","US..SKEW"])` 全部带 `data_date`，
同源同日，天然解决「VIX 10/23 与 VIX3M 10/22 混比导致 `term` 误判」的问题。

---

## 4. 单位与口径换算表（踩坑前置）

| 富途代码 | 含义 | 换算 | 陷阱 |
|----------|------|------|------|
| `US..TNX` | 10Y 收益率指数 | ÷10 | 与财政部 par yield 差 ~1bp，可校验不可替代 |
| `US..FVX` / `US..TYX` | 5Y / 30Y | ÷10 | 同上 |
| `US..IRX` | 13 周**贴现率** | ÷10 | **≠ 3M 票息等价收益率**（实测差 −18.7bp），不可填 `curve["3 Mo"]` |
| `US..SPX` 等 | 指数 | 前缀是**双点** `US..`，单点 `US.SPX` 返回 invalid_symbol | 指数与股票命名空间不同 |
| `index_raise_count` | 成分股上涨家数 | 直接使用 | 仅当日、不含均线广度 |
| `US.CLmain` / `US.GCmain` | 期货**主连** | 直接使用 | 连续合约含换月，且为实时盘（10-30 结算 104.12 vs 11-02 17:55 报 99.55），与 Yahoo 前月口径不同 |
| `quote_valuation_detail` PE | 指数 PE | 直接使用 | 与 multpl 差 1.23 点，来源不同 |

---

## 5. 实测中发现的既有问题（与富途无关，建议修）

### 5.1 `structure.regime` 文案与判定条件不一致（2026-11-02 已修）

`fetch_us_market_daily.py:281-284`：

```python
if spx_d1 < 0 and spread > 0.2:
    regime = {"code": "structural-deai", "label": "结构性去AI",
              "desc": "指数下跌但等权上涨——抛压集中在权重/AI 链，多数个股在涨"}
```

- `spread = rsp_d1 − spy_d1`，条件实际是「等权**相对抗跌** >0.2pp」，不是「等权上涨」
- 2026-10-30 实例：SPX −1.82、RSP **−0.79**（下跌）、spread +0.98 → 触发 `structural-deai`，
  但 desc 写「等权上涨 / 多数个股在涨」，与事实相反
- 且与 handoff §4b 规则 6 冲突：该规则要求「全面避险 = 指数跌 + RSP 跌 + AI 链跌 + `sector_up≤2`」，
  当日 `sector_up=6`，按文档应为 `mixed-pullback`（分化回落），代码却给了 `structural-deai`

**修法**：抽出纯函数 `classify_regime()`，该标签要求等权**实际上涨**；等权下跌时按
「AI 链超指数 >0.3pp 或 `sector_up≥3`」分流到 `mixed-pullback`，否则 `broad-riskoff`。
10-30 现判为「分化回落」。回归用例 `tests/test_us_market_regime.py`（9 项全过）。
已发布的历史快照**不重建**，20261030 仍带旧标签。

### 5.2 S&P100 近似口径高估广度（2026-11-02 已改默认）

- 10-30：S&P100 近似 48 涨 / 47 跌（50.5%），全成分股 228 涨 / 275 跌（**45.3%**）
- 近似口径由 95 只蓝筹构成，天然偏向权重股，在「权重与广泛个股背离」的日子里会给出反向信号
- 建议：日常仍用 sp100 提速，但**判断「权重拖累 vs 广泛下跌」时应升级到 sp500**，
  或直接采用富途 `index_raise_count/fall_count` 做交叉验证

---

## 6. 建议方案：管线不动，加一层 Futu 校验

**已实现（2026-11-02）**：`scripts/check_us_market_futu.py` —— 读快照 + `tmp/futu_<date>.json`，
输出 `tmp/futu-crosscheck/<date>.md` 对账表，**不写快照、不动前端、不进 git**（`tmp/` 已忽略），
因此与每日自动化不共享任何写路径。节奏建议**周频**（周五收盘后），5 次调用约 10 秒。

```bash
# 1) agent 用 futu-mcp 抓数 → tmp/futu_<date>.json（字段见脚本 docstring）
# 2) 对账（退出码 1 = 有 CRIT）
python scripts/check_us_market_futu.py --date 20261030
```

| 调用 | 用途 | 告警条件 |
|------|------|----------|
| `quote_market_snapshot(["US..SPX"])` | 全成分股涨跌家数 | 口径降级且 adv_ratio 偏差 >5pp → CRIT |
| `quote_stock_quote(["US..VIX","US..VIX3M","US..VVIX","US..SKEW"])` | 同日校验 | 日期不一致 → CRIT；读数差 ≥0.5 → WARN |
| `quote_stock_quote(["US..TNX","US..FVX","US..TYX"])` | 三点收益率 | >3bp → WARN；>10bp → CRIT |
| `quote_stock_quote(指数)` | 收盘价 | 偏差 >0.05% → CRIT |
| `quote_valuation_detail("US..SPX")` | 日频 PE 分位 | 恒为 INFO（来源定义不同） |

**未打通**：用 `quote_stock_screen` 的 `indicator_positional_query` 统计「站上 MA200 只数」，
两次调用均返回 `orchestration error`（基础筛选用例可正常返回 `total=9486`），暂按不可用处理；
即便打通，其口径为全美股而非 S&P500 成分股，仍需谨慎。

---

## 7. 决策状态

- ✅ **已定（2026-11-02）**：广度默认切全成分股（`sp500` + 本地缓存兜底），富途只做校验、不写快照
- ✅ **已定（2026-11-02）**：`regime` 按文档收紧；已发布历史快照不重建
- 待定：富途 PE 是否与 multpl 并列上线（当前仅在校验报告里并列，线上仍是单源 multpl）
- 待定：周频富途校验是否写进每日自动化的提示词（现在靠人工触发）
