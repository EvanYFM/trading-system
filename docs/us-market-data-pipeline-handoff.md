# 美股与美债仪表盘 · 数据获取全流程 Handoff

> **用途**：交付/协作/断点续跑的完整操作手册，对齐 `docs/ashare-data-pipeline-handoff.md` 体例。
> **线上**：https://evanyfm.github.io/futures-workstation/us-market/ （主站「美股美债」标签页，iframe 嵌入）
> **调度**：WorkBuddy 定时自动化，每周二至周六 07:00（北京时间，美股交易日次日）
> **首次上线**：2026-10-21（P0–P3：核心五模块 U1/U2/U2b/B1/B2/B3）

---

## 1. 产出物与目录结构

```
已有网站优化/
├── trading-system-fresh/               # 私有源码仓（管线所在）
│   ├── scripts/fetch_us_market_daily.py   # 采集+计算+组装 一体脚本（唯一入口）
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
| 3 | 发布 | 自动化内完成 | 仅 `us-market/data/**` 入 `us-market:` 提交（**禁用 `data:` 前缀**）→ `git pull --rebase` → push |

手工发布等价命令见 §6。休市日：Yahoo 最新交易日 == 已有最新快照 → 幂等退出，无需人工干预。

## 3. 数据源矩阵

| 数据 | 源 | 认证 | 降级 |
|------|----|------|------|
| 指数/ETF/个股/VIX/DXY/黄金/原油 | Yahoo v8 chart API | 无需 | 单 symbol 失败该字段显示「—」（逐 symbol 隔离，不拖垮全量） |
| 美债全期限名义/实际收益率 | home.treasury.gov 日度 CSV（2025+2026 两年） | 无需 | 该年获取失败 → notes 标注，B2/B3 显示「—」 |
| 债务总额/时钟增速 | Treasury Fiscal Data `debt_to_penny`（260 条） | 无需 | 失败 → 时钟「—」 |
| 年利息支出 | Treasury `interest_expense`（FY 累计全科目求和） | 无需 | 失败 → 「—」 |
| 期限溢价 ACMTP10 | NY Fed ACMTermPremium.xls（日度表，10MB，xlrd 解析） | 无需 | 失败 → 三因子中该项「—」 |
| 债务/GDP、赤字 | FRED（GFDEBTN/GDP、MTSDS133FMS） | `macro-workstation/config/fred_api_key.txt` | **2026-10-21 FRED 全站在维护**，该两项暂显示「—」，恢复后脚本优先走 FRED |

**当前「—」项**：债务/GDP（FRED 维护中）、盘中手动运行时的当日涨跌（自动调度 07:00 跑则无此问题）。

## 4. 快照契约要点

必含顶层键：`date / date_display / generated_at / meta_chips / notes / market / sectors / ai_tech / debt / rates / calls`

- `market.indices[].{key,name,price,d1,d5,d20,d60,rs20,spark}`；`market.cross[]` 同构（无 rs20）
- `sectors.grid[]`（11 只 SPDR 指标块）；`sectors.roll.{dates,rows[].cells}`（5 日逐日涨跌）
- `ai_tech.{mag7[],stocks[](19 只带 theme 标记),themes[](等权篮子 d5/d20/up20_count)}`；themes 已按 d5 降序
- `debt.{total,as_of,per_second_rate,per_capita,population_note,interest_expense,history[]}`（history 260 条）
- `rates.{curve,curve_1w,curve_1m,curve_1y,spreads{ s2s10,s3m10,inverted },hist_10y,hist_2y,real10,breakeven10,term_premium10,factor_hist{nominal,real,breakeven}}`
- `calls`：机器管线恒为 null；研判由复盘流程后续写入（cards[{tag,cls,t,b,e}] + sig），前端有才渲染

## 5. 已知工程坑

1. **盘中运行口径**：Yahoo 当日 K 线为盘中未完成数据。自动调度 07:00（北京时间）跑拿到的才是完整收盘。手动 `--force` 重建盘中快照会覆盖收盘快照——**避免在美股开盘时段（北京时间 21:30–次日 05:00，夏令时）跑 --force**。
2. **ACM 文件 10MB**：每日下载一次，xlrd 解析秒级。若 NY Fed 改版 `.xls` 链接，先 curl 确认仍 200。
3. **FRED 维护期**（2026-10-21 实测全站 Site Maintenance）：`fredgraph.csv` 与 api 端点均不可用， debts/GDP 显示「—」属预期，恢复后自动回填。
4. **Yahoo 限流**：逐 symbol 0.25s 间隔 + 单 symbol 失败隔离。若大面积失败，降并发/加间隔重跑。
5. **xlrd 依赖**：已 vendor 到 `scripts/vendor/`，零安装；不要 pip 装到全局。
6. **幂等退出会掩盖盘中快照**（2026-10-22 实测）：若某日快照已在**盘中**生成（如 23:16 北京时间 = 11:16 美东），
   次日 07:00 调度不带 `--force` 时会直接「已存在，幂等退出」，线上将长期停留在盘中价。
   判定方法：读快照 `generated_at`，若其落在美东盘口时段（北京 21:30–次日 05:00，夏令时），
   则在收盘后一次调度用 `--force` 重建；07:00 不在禁跑窗口内，安全。反例证据：重建后 SPX 7742.42→7757.17、债务 as_of 前移一日。
7. **git 发布**：快照提交**不要用 `data:` 前缀**——guard-data-publish 白名单只放行 `data/**`（仓库根 data 目录），`us-market/data/**` 不在其内会被拒（同 a-share 先例：其提交用 `a-share(每日快照):` 前缀，守门跳过非 data: 提交）。正确姿势：提交信息 `us-market: publish YYYYMMDD ...`，且只 add `us-market/data/**`；子站前端/主站改动走独立 `feat:` 提交；push 前必 `git pull --rebase origin main`。

## 6. 手工发布等价命令

```bash
cd "C:/Users/29266/WorkBuddy/已有网站优化/trading-system-fresh" && \
"C:/Users/29266/.workbuddy/binaries/python/versions/3.13.12/python.exe" scripts/fetch_us_market_daily.py
cd "C:/Users/29266/WorkBuddy/已有网站优化/futures-workstation-deploy2" && \
git add us-market/data && \
git commit -m "us-market: publish <YYYYMMDD> 美股美债快照" && \
git pull --rebase origin main && \
git push origin main
```

> 顺序要点（2026-10-23 实测）：脚本刚写完数据时工作区是脏的，**先 `pull --rebase` 会 exit 128 被拒**。
> 必须先 `add` + `commit` 落盘，再 `pull --rebase`（可把提交 rebase 到远端并行提交之上），最后 push。

## 7. 验收清单

- [ ] 快照 JSON 全部核心字段非 null（或为已知「—」项且有 notes 标注）
- [ ] 本地 `python -m http.server` 预览：charts ≥ 6 渲染、无空白模块、红涨绿跌
- [ ] 线上 `us-market/data/dashboard-meta.json` latestDate = 美东最近交易日
- [ ] `data:` 提交 CI（guard-data-publish）success
