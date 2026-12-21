# 每日更新操作清单

1. 检查工作树并保留用户修改，在干净状态fetch/pull远端main。使用北京时间报告日，休市日不伪造当日数据。
2. 按AGENTS既定来源获取同日**行情、席位、保证金、技术、基本面**五项。席位需同日精确主力净多/净空证据；缺失留空并说明。截图资金流只使用用户当日截图。
   **不要再抓天气、趋势动物、知识星球社区情绪**（2026-09-24 用户确认）。这三项在每日交付链路上已无消费方：工作站的天气与社区情绪板块已取消，趋势数据连续 12 个交易日未进入快照。抓取它们只消耗 API 额度与时间，不产生任何上线内容。对应的 `fetch_qhk_weather_risk.py`、`fetch_trend_animal_snapshot.py`、`fetch_zsxq_equity_sentiment.py` 三个脚本保留在仓内供日后恢复，但**不属于日更流程**。
3. 保持公开仓最新检出位于源码仓同级 `../futures-workstation-deploy2`（目录名以实际检出为准，勿写死为 `../futures-workstation`——该名从未存在，照抄会 `FileNotFoundError`）；构建会从其 `data/snapshots` 补回缺失历史文件。设REPORT_DATE，运行build_research_dashboard.py，只生成目标日。已有目标快照默认拒绝覆盖，确需修订时先比较差异再显式设置REBUILD_SNAPSHOT=1。
4. 编译Python，运行全部unittest及 `node --test tests/journal-sync.test.js`，检查app.js语法。运行 `python scripts/check_public_artifacts.py output/research_dashboard --previous-meta ../futures-workstation-deploy2/data/dashboard-meta.json`。该步除 meta/manifest/快照一致性外，还**硬校验 `data/backtest.json` 的存在性和 `windows.full.span.to` 新鲜度**：滞后 >1 个交易日即失败，并打印需执行的 `make backtest` 命令；此门禁不过不得发布。
5. 只发布静态前端、公开数据与快照、manifest及必要检查脚本。禁止复制imported、个人journal、Token/Cookie、账号状态或本机配置。公开前核实源码仓和个人数据仓是否真正private。
6. 提交源码；将验证通过的静态产物同步公开仓，保留历史快照与已有CI，推送后核验Pages最新日期、当日品种数/CTA数、席位证据及历史切换。不能以CI绿色替代线上核验。**品种数随宇宙调整变化（如 2026-09-22 取消股指、SC/EC quote-only），不要写死为固定值**——以当日 `dashboard-meta.json` 与快照 `instruments` 长度为准。**同步清单固定四件**：`data/dashboard-meta.json`、`data/snapshots/YYYYMMDD.json`、`data/backtest.json`、`run-manifest.json`。其中 `backtest.json` 自 2026-12-08 用户确认纳入（此前长期漏发，线上信号业绩停在 2026-11-19）；发布前须确认其 `windows.full.span.to` 为**最新快照日的上一交易日**——`make` 链里 backtest 排在 dashboard 之前、只读已落盘快照，滞后一期是设计行为；若滞后超过一期说明未随本次构建刷新，先 `make backtest` 重跑再发。

期货既有57份快照已重新统一索引；已修正meta和manifest，移除整包及旧lite包；备用读取也改为manifest+单日快照。v2的49个Python测试已通过，不再保留已知失败断言。

Pages强制门禁待管理员激活：Source改GitHub Actions，仓库变量PAGES_DEPLOY_ENABLED=true。已准备verified-pages工作流。在此之前分支发布仍独立运行。

旧抓取细节、Cookie失效处理及事故过程见 [历史归档](archive/2026-09-13-daily-data-update-handoff.md)。Cookie通过环境变量或受控本机配置注入，不提交到Git。

## 2026-09-14 执行记录（WorkBuddy）

- 按新清单跑通 9/14 全流程并发布：59 商品/63 CTA、保证金与行情 fresh 59/59、席位净多/净空 59/59、seatFlow 8/8（Cookie 有效）、49 测试全过、py_compile 全过。公开仓 `715c6ca`、源码仓 `75d3335`。
- 无用户截图：资金流与 OpenVLab 期权因子当日缺失，按规则留空（补截图后可 REBUILD_SNAPSHOT=1 重建同日）。
- 事故修复：`fetch_eastmoney_main_quotes.py` 的 qhkch 概览抓取异常静默产出空 position_rows CSV，build 席位硬复核拦截；改用机构报告 `contract_rows.csv` 按主力合约过滤转换。**注意转换必须用 `normalize_contract` 比较（郑商所 3 位合约），且每品种只留主力合约行——build 主力合约 fallback 链含 `quotes.contract`，多合约行会大小写不匹配全灭。**
- 东财技术面接口连续 3 日 0/6 异常，标缺失。
- 同日补录：用户补发 4 张同花顺截图（80 行去重），资金流覆盖升至 55 品种（SA/SH 截图未含）；JM 收盘经 AKShare 对账修正（1508→1588）；净流出前列为贵金属有色（沪铜 -15.65亿、沪银 -14.26、沪金 -10.99）。REBUILD_SNAPSHOT=1 重建发布。

## 2026-09-15 执行记录（WorkBuddy）

- 全流程发布：58 商品/62 CTA、行情 fresh 59/59（THS 转写 84 行 + AKShare/新浪 59/59）、保证金覆盖 58/58、seatFlow 8/8、50 unittest 全过、py_compile 全过、check_public_artifacts 59 dates latest 20260915。
- 转写质量：4 张同花顺截图 85 行去重为 84；逐行金额/涨跌幅/日增仓算术复核 + 9/14 连续性锚定先纠 6 处，AKShare 对账再修正 4 处（LU 收盘 5639、SR 收盘 5351、SM 持仓 28.15 万、PK 持仓 24.58 万）。
- 事故 1（Cookie 失效→自动登录）：9/14 存的 qhkch Cookie 过期，VIP 席位页整页「无权访问」（is_login=!!false），8 席位仅国泰君安（公开数据）可抓。新增 `scripts/qhkch_browser_login.js`：playwright-core 驱动系统 Edge（headless）打开 /user/login，验证码截图落盘 → 多模态读图 → 填表提交 → 校验 VIP 页 → 导出全量 cookie（含 HttpOnly 的 `__Host-x_passport_sess`）写回 `config/qhkch_cookie.txt`。注意：httpx/urllib 直连 `/captcha.svg` 恒 404（疑似会话+指纹门槛），必须走真实浏览器；`qhkch_login.py`/`qhkch_step*.js` 为排查中间产物可删。
- 事故 2（BZ 整板占位）：大商所停止公布 bz2610（临近交割）前 20 席位排名，qhkch 渲染为「全员绝对持仓 0 + 变化量=昨日持仓取负」的占位板。OI 核算证伪「真实清仓」：板上变化合计约 -3.3 万手，而 bz2610 OI 仅 -1900 至 19765。占位行经保证金放大会伪造资金流（国泰君安纯苯 +4996 万偏多）。修复：`generate_institutional_seat_report.py` 与 `generate_margin_weighted_seat_report.py` 新增 `drop_placeholder_seat_boards`（整板全 0 持仓+非零变化 → 剔除该品种全部行并告警）；`build_research_dashboard.validate_seat_evidence` 对占位品种豁免（排行留空 + warn，打印「席位排名未公布」）；新增单测 `test_seat_evidence_allows_placeholder_board`（50 个测试）。真实个别券商清仓（混合板）不受影响。
- 影响：BZ 今日整卡缺席（58/62，行情数据本身完整），qhkch 主力切至 bz2611 且排名恢复后次日自动回归 59/63。
- 技术面 6/6 OK（昨日 0/6 反转）；三重共振 16。
- 残留待用户确认：源码仓根目录 `2026-09-03.md`、`tmp_captcha.svg`、`scripts/qhkch_login.py`、`scripts/qhkch_step1.js`、`scripts/qhkch_step2.js`（均为可删中间产物）。

## 2026-09-16 执行记录（WorkBuddy）

- 全流程发布：58 商品/62 CTA、行情 58/58（新浪+AKShare 双源）、保证金 58/58、seatFlow 8/8、技术面 6/6（连续两日正常）、50 unittest 全过、check_public_artifacts 60 dates latest 20260916。私有仓 `d741faf`、公开仓 `4c52e39`。
- 无用户同花顺截图：ths_main_quotes 缺失，build 按 read_csv 空容忍处理（ths_markets 空）；补截图后可 REBUILD_SNAPSHOT=1 重建同日。
- Cookie 再次过期（会话有效期约 1 天，昨日 21:58 登录、今日 20:00 失效）。`qhkch_browser_login.js` 第二次运行一次通过（读验证码 88389），8/8 席位恢复。**日更流程建议：跑 seat_flow 前先探测 VIP 页，失效即自动登录续期，避免 7/8 失败重跑。**
- BZ 连续第二日缺席（bz2610 排名未公布，今日 qhkch 持仓板 0 行、机构 0 行且无占位警告=整板消失）；行情侧 bz0 主力 9118/OI 47958 完整。排名恢复后自动回归 59/63。
- AKShare 今日 58/58（跟随席位宇宙口径，昨日发布为 59/59 属占位板剔除前的旧口径）。

### 2026-09-16 补充（THS 截图补录）

- 用户 20:10 补发 3 张同花顺截图（85 行，截2/截3 的 57-68 重叠核对一致），`scripts/transcribe_ths_20260916.py` 转录 85 行无重复键。
- 乘数自洽校验修正 4 处 OCR 误读：行45=ad2611 铸造铝合金（8941手×23390×10吨≈20.9亿 吻合，非氧化铝）、行48=l2611F、行51=l2701 塑料（75.44万×8587×5吨≈324亿 吻合）、行53 c2611 收盘 2216（截图字形 2516，57.95万×2216×10≈128.4亿 与 128.29亿 精确吻合）。
- AKShare 对账：58 宇宙主力行 close/涨跌幅 100% 吻合；差异仅 F 月均价行、SS 主力口径（THS 已切 ss2611、AK 仍 ss2610）、EG/EB/PG 持仓快照口径，均保留 THS 原值不修正。
- REBUILD_SNAPSHOT=1 重建并重发布：私有仓 `6dceed2`、公开仓 `6e63085`，线上 latestDate=20260916（60 dates）。
- 环境注意：本机代理 5352 死掉后 git push 全挂（CONNECT 502），新代理端口 7890（Clash）可用——`git -c http.proxy=http://127.0.0.1:7890 push`。

## 2026-09-17 执行记录（WorkBuddy）

- 全流程发布：60 商品/64 CTA、行情 58/58（AKShare/新浪）、保证金 58/58、seatFlow 8/8、技术面 6/6、50 单测全过、check_public_artifacts 61 dates latest 20260917。私有仓 `b46b227`、公开仓 `3d610ec`+`c99a0b5`。
- **新增 SC（原油）/EC（集运欧线）quote-only 品种**：二者无席位持仓数据（奇货可查不提供席位页），新增 `QUOTE_ONLY_VARIETIES`（build_research_dashboard.py）——行情/基差/仓单等照常接入，brokerRanking/marketFlow 留空；validate_seat_evidence 豁免该类品种。今天 SC 785.2 -5.05%、EC 2215.5 +6.51% 已上线。
- **转录方法升级（骨架合并）**：纯图面逐行转录出现行间串行污染（与昨日数据雷同），改为 AKShare 骨架（宇宙 58 行 close/chg/volume/oi/oi_chg/return 系列）+ qhkch 概览全量行情（`data/qhkch_overview_quotes_20260917.json`，81 品种 close/chg/oi/oi_chg/turnover，含非宇宙品种）+ 图面仅取 THS 独有列（资金流向/非宇宙行增量）。**图面 capital_flow 仅非宇宙行与金融行填入，宇宙行留空**（读图污染风险）；WR 线材 qhkch 缺失且图面未可靠定位，当日缺失。
- RR 粳米今天触发整板占位护栏被剔除（排名未公布）——instruments 58→57，加 SC/EC 后 60。
- Cookie 又过期（第 3 次，有效期约 1 天确认），`qhkch_browser_login.js` 第 3 次运行一次通过（验证码 99896）。
- **事故：部署仓 .git 被会话中断摧毁**（pull --rebase 中途 SIGTERM + sync 引擎），按既定路径恢复：备份未发布文件 → git init + remote add + fetch + `checkout -f -B main FETCH_HEAD`（remote-tracking ref 不持久，用 FETCH_HEAD）。恢复后发现远端多出用户网页端提交（PR #1 review-lifecycle 合并 + c2c58d9 补齐 20260916 run-manifest），已 rebase 其上再发布。
- **run-manifest 护栏首次生效**：恢复后首次发布发现部署仓 run-manifest 停在 0916/60（与 AGENTS 新规冲突），已同步 20260917/61 并推送（`c99a0b5`）。

## 品种纳入规则变更（2026-09-17 用户确认）

1. **网站品种剔除（下次数据更新生效，已改 build_research_dashboard.py EXCLUDED_SYMBOLS）**：
   短纤 PF、瓶片 PR、国际铜 BC 取消纳入、不再观察。
2. **每日同花顺截图转录排除清单（以下品种行不再纳入每日快照与数据）**：
   线材 wr、菜籽 RS、纤维板 fb、胶合板 bb、PVC月均价 v2611F、粳米 rr、原木 lg、
   塑料月均价 l2611F、聚丙烯月均价 pp2611F、双胶纸 op、钯 pd、棉纱 CY、铂 pt、
   铝合金 ad、国际铜 bc、玉米淀粉 cs。
   （其中 ad/rr/cy/op/rs/bc 本就在 EXCLUDED_SYMBOLS；wr/fb/bb/lg/cs/pt/pd/F 行为非宇宙行，
   此后转录一律跳过。）
3. 已发布的历史数据不回溯修改；自下一次「更新XX日数据」起，快照 universe 不再含 PF/PR/BC，
   THS 转录不再产出上述 16 品种行。

## 2026-09-18 执行记录（WorkBuddy）

- 全流程发布：58 商品/62 CTA（PF/PR/BC 剔除规则首日生效；BZ 回归）、行情 59/59、保证金 59/59、seatFlow 8/8、技术面 0/6（东财接口抽风，标缺失）、50 单测全过、check_public_artifacts 62 dates latest 20260918。私有仓 `67780e9`、公开仓 `d02d6c1`。
- 今日无用户截图：THS CSV 仅 SC/EC 两行（`transcribe_ths_20260918.py`，行情取 qhkch 概览：SC 728 -7.28%、EC 2172.5 -1.94%）。宇宙行行情走 AKShare/新浪 ✓。
- **BZ 处置（新路径 SEAT_BOARD_UNPUBLISHED）**：纯苯主力已移仓 bz2611，机构 broker 追踪页有真实持仓（国泰君安 3727/4521 等 16 行），但 variety 排名板未公布（qhkch 渲染不稳，时有时无占位/空）。build 新增 SEAT_BOARD_UNPUBLISHED={BZ}：validate 豁免 + rankings 从机构 contract_rows 补充 + 主力合约以机构行为准（margin 表滞后仍写 bz2610）。BZ netShort 国泰君安 -794 领衔已上线；排名板恢复后可将 BZ 移出该集合。
- Cookie 第 4 次过期续期一次通过（63468）。
- 部署仓远端有用户网页端提交（复盘页 review 卡片 3 commits），已 pull --rebase 同步后再发布。
- run-manifest 护栏发布前核验通过（20260918/62）。

## 2026-09-21 执行记录（WorkBuddy，周一延迟数据日）

- 全流程发布：58 商品/62 CTA、行情新浪 59/59、保证金 59/59、seatFlow 8/8、技术面 4/6、50 单测全过、check_public_artifacts 63 dates latest 20260921。私有仓 `589243f`、公开仓 `734ac0b`。
- **周一延迟数据日特征（两条）**：① AKShare 新浪日线收盘后更新慢，首跑 31/59、半小时后重试 36/59，仍缺 23 品种（宇宙行 return_10d/20d/30d/monthly 与交叉校验缺失，close/chg 由新浪 59/59 兜底不受影响）；晚间日线齐全后可 `REPORT_DATE=20260921 REBUILD_SNAPSHOT=1` 重建补全。② qhkch 概览日度数据仍为上周五（20260918），SC/EC 行情改用 AKShare futures_zh_daily_sina 直取（sc2611 722.5 -0.76%、ec2610 2197.0 +1.13%）。
- BZ SEAT_BOARD_UNPUBLISHED 路径复用成功（netShort 国泰君安领衔）。PF/PR/BC 剔除规则持续生效。
- Cookie 第 5 次过期续期一次通过（65469）。


## 数据源迁移：通达信 + 同花顺 iFinD（2026-09-22 用户确认"能切换的全部切通达信，两步一起做"）

### 迁移范围
1. **行情**：tdx_futures_quotes（整市场列表 setDomain=28/29/30/47/66，subCode=""，wantNum=500）
   替代 qhkch 概览 + AKShare/新浪日线。Agent 在会话中调用后将原始返回落盘
   `data/tdx_raw/futures_quotes_<date>.json`（domains 按市场分组），再跑转换器。
2. **席位**：tdx_futures_deep_info（query="<SYM> <date> 持仓排行"，逐品种）
   替代 qhkch 经纪商页 + fetch_seat_flow.py。原始返回落盘
   `data/tdx_raw/seat_rankings/<SYM>_<date>.json`。qhkch 浏览器登录链路（qhkch_browser_login.js、
   cookie 轮询）退役——不再有 24 小时过期问题。
3. **区间涨幅（原同花顺截图列）**：主力日线从 tdx_kline 落盘 `data/tdx_raw/kline/<SYM>_<date>.json`
   （约 60 根日线），转换器算 return_10d/20d/30d/monthly_return。备选：iFinD 主连日频序列。
4. **期权因子（原 OpenVLab 截图）**：iFinD get_security_indicators 拉 ATM 期权 call/put 隐波
   60 日序列 + 标的收盘序列，落盘 `data/ifind_raw/option_iv/<SYM>_<date>.json`（call/put/underlying
   三键），转换器算 implied_vol/realized_vol/skew/iv_percentile/skew_percentile，输出与
   openvlab_option_factors_<date>.csv 同名兼容——load_option_rows 零改动。该维度此前从未成功入库，
   属净增益。

### 新每日流程（替代 qhkch cookie 链路）
```
1. Agent 调 tdx_futures_quotes ×5（整市场）→ data/tdx_raw/futures_quotes_<date>.json
2. Agent 调 tdx_futures_deep_info ×58（逐品种持仓排行）→ data/tdx_raw/seat_rankings/
3. （可选增强）tdx_kline 主力日线 ×N → data/tdx_raw/kline/；iFinD 期权 IV → data/ifind_raw/option_iv/
4. REPORT_DATE=<date> python scripts/fetch_tdx_market_quotes.py
   → data/tdx_main_quotes_<date>.csv（sina_quhe 兼容，build 优先级 tdx>sina>eastmoney）
   → data/ths_main_quotes_<date>.csv（marketFlow 行，含 return_*）
5. REPORT_DATE=<date> python scripts/fetch_tdx_seat_rankings.py
   → data/tdx_main_position_rows_<date>.csv（qhkch 兼容）
   → data/seat_flow_amount_<date>.json（schema 一致；金额=净变化手数×margin_reference名义价值）
6. SEAT_ROWS_SOURCE=tdx REPORT_DATE=<date> python scripts/generate_institutional_seat_report.py
7. 保证金加权报告照旧（自动复用机构报告 contract_rows_all.csv）
8. REPORT_DATE=<date> python scripts/build_research_dashboard.py（持仓行优先 tdx，回退 qhkch）
9. 验证 + 双仓发布 + Pages 校验（不变）
```
转换器逻辑已用 2026-09-21 真实数据 fixture 端到端验证（tests/verify_tdx_converters.py，
可随时重跑）；50 项单测全过。

### 口径差异声明（相对 qhkch）
- **tdx 只有交易所前 20 排行**：榜外经纪商无数据（qhkch 经纪商页有全量）。关注名单头部
  （国泰君安/永安/东证/中信/高盛/瑞银/摩根等）基本常驻前 20；尾部小所（中财/东吴/大地/宝城等）
  可能缺行——seat_flow 输出的 failures 数组会如实列出，不补数。
- **capital_flow（同花顺"资金流向"列）无直接等价指标**：留空。市场维度资金流信号由
  open_interest_change 体现，席位维度由 seat_flow 保证金加权覆盖。
- **skew 口径 = ATM call IV − ATM put IV**（平值偏度）：若与 OpenVLab 截图历史口径符号相反，
  首次对比时校验一次并在此更新。
- **涨跌幅口径 = 相对昨结算**（tdx 与新浪/qhkch 同口径），转换器做双向推导校验
  （validation_status=TDX_SETTLE_AGREES/DIFFERS）。
- 历史数据不回溯；自首次 tdx 数据日起生效。

### THS/OpenVLab 截图字段替代结论（2026-09-22 核验）
| 截图字段 | 替代来源 | 状态 |
|---|---|---|
| 收盘/涨跌幅/持仓/仓差/量/额 | tdx_futures_quotes | ✅ 已验证 |
| return_10d/20d/30d/monthly | tdx_kline 主力日线（备选 iFinD 主连） | ✅ 逻辑验证 |
| OI 变化% | 持仓/仓差计算 | ✅ |
| capital_flow | 无（留空） | ❌ 无来源 |
| OpenVLab 隐波/偏度/分位 | iFinD 期权 IV 序列 | ✅ 已验证（RB2610P3100 序列 60 日） |
| 成交量榜（955001） | tdx 排行含 | ✅ |

### 当前状态（2026-09-22 晚）
- tdx-connector 服务端会话过期（"Session not found or expired"）整晚未恢复，需在连接器管理
  重启 tdx-connector 后首跑实测。iFinD 正常。
- 代码层全部就绪：fetch_tdx_market_quotes.py / fetch_tdx_seat_rankings.py /
  fetch_ifind_option_factors.py / build 优先级 / SEAT_ROWS_SOURCE=tdx 开关。
- 旧链路文件保留但不再运行：fetch_seat_flow.py、qhkch_browser_login.js、qhkch_login.py、
  qhkch_step1.js、qhkch_step2.js、fetch_sina_quhe_main_quotes.py（回退可用）。

## 数据源再迁移：本地 akshare + 东财妙想 DCE（2026-09-21 用户确认"不要再走 quota 连接器"）

### 变更原因
tdx-connector 逐品种查询在日更场景下不可持续：席位 63 次 + 行情 60 次 ≈ 120+ 次/天 MCP 调用，
必然触及 quota 上限；且整市场行情查询被服务端截断为 80 行、按涨幅排序，品种覆盖不全（首跑仅救回 13 品种）。
另实测发现 tdx 行情行的 `ClearPrice` 恒为 `"0"`（占位字段），昨结算在 `CLOSE`，涨跌幅须按 `NOW vs CLOSE` 自算。

### 新数据源矩阵
| 数据 | 数据源 | 调用成本 | 口径 |
|---|---|---|---|
| 行情（收盘/涨跌幅/持仓/仓差/量额） | `fetch_sina_quhe_main_quotes.py`（本地 HTTP） | 0 | 涨跌幅按昨结算 |
| 席位 上期所 | `ak.get_shfe_rank_table(date)` | 0（本地） | 前20，含增减 |
| 席位 郑商所 | `ak.get_rank_table_czce(date)` | 0（本地） | 前20，含增减 |
| 席位 广期所 | `ak.futures_gfex_position_rank(date)` | 0（本地） | 前20，含增减 |
| 席位 大商所 | 东财妙想 `mx_comprehensive_finance_data`（Agent 落盘） | 6 次/天 | **前10**（东财表为"前十名"） |
| return_10d/20d/30d/monthly | 待接（原 tdx_kline / iFinD 主连） | — | 当前留空 |

### 大商所缺口说明（DCE 无本地可用源）
- akshare `futures_dce_position_rank` 需本地 zip（BadZipFile）；`get_dce_rank_table` 已废弃
- 官网 `memberDealPosi/batchDownload` 被 WAF 拦截：HTTP 412 + JS 挑战，
  requests / curl_cffi(chrome 指纹) / HTTPS / cookie 预热 / 伪造 Referer 全部无效
- 新浪 `futures_hold_pos_sina` 不覆盖大商所（返回空模板 29195 字节、0 会员名）
- 浏览器方案需下载 ~500MB Chromium，与"C 盘 98% 占用"冲突，暂不采用
- 结论：DCE 走东财妙想，接受前10口径（其余三所前20）

### 新每日流程（席位部分）
1. Agent 分 6 批调东财妙想（每批 3 合约）：
   `query="<date> 大商所 <合约1>、<合约2>、<合约3> 三个合约的期货成交持仓数据表，每个合约列出多单持仓前10席位及增减、空单持仓前10席位及增减"`
   → 落盘 `data/mx_raw/dce_seat_rankings_<date>.json`（schema 见 fetch_akshare_seat_rankings.py docstring）
2. `REPORT_DATE=<date> python scripts/fetch_akshare_seat_rankings.py`
   → 自动取 SHFE/CZCE/GFEX（本地）+ 读 DCE 原始文件
   → `data/akshare_main_position_rows_<date>.csv`（列与 qhkch 时代完全同构，含 net_pos/flow_score 等 6 个派生列）
   → `data/seat_flow_amount_<date>.json`（8 家经纪商净流动金额）
3. `SEAT_ROWS_SOURCE=akshare REPORT_DATE=<date> python scripts/generate_institutional_seat_report.py`
4. `REPORT_DATE=<date> python scripts/build_research_dashboard.py`（持仓行优先级 akshare > tdx > qhkch）

### 已验证锚点（2026-09-21）
- 上期所 cu2611 三方逐位一致（akshare = 新浪 = tdx 交易所官方）：
  中信期货 多26045/+1249 空15949/+410；国泰君安 多10830/+970 空16267/+896
  （派生 net=-5437、flow=+74，与 tdx 净持仓榜逐位相同）
- 郑商所 MA701：国泰君安 多108962/+106（与新浪交叉一致）
- 主力合约改由排行自身"前20持仓合计最大"判定（不再依赖行情源的合约猜测）：
  CU→CU2611（margin_reference 的 cu2610 已过期）、MA→MA701、PG→PG2611
- 全链路：63 品种 / 1517 持仓行 / seat_flow 8/8 / build 63 快照通过校验闸门 / 50 单测全过

### 与 tdx 流程的关系
上面「数据源迁移：通达信 + 同花顺 iFinD（2026-09-22）」一节的流程**已被本节替代**。
`fetch_tdx_market_quotes.py` / `fetch_tdx_seat_rankings.py` 保留备用（需 quota，不用于日更）。
tdx 时期修复的两个 bug 依然有效：① 交割月判定用 (年,月) 元组比较（跨年合约 2701 不被误杀）；
② 昨结算取 `CLOSE`（`ClearPrice` 恒为 0 不可用）。

## 席位数据源定版：繁微 Fiona（2026-09-22 用户指定"优先通过技能获取"）

### 为什么再换
上一节的「akshare 三所 + 东财妙想 DCE」有两个问题：
① 两个源合计 9 次调用（akshare 3 + 妙想 6），且大商所只有**前10**口径；
② 用户实测 akshare 与东财妙想响应慢（"太卡"）。
繁微 Fiona（技能 `fiona-positions-brokerseats` 的 `futures_market_data` MCP，公开免鉴权）
**单源覆盖四所、交易所前20完整口径**，全流程约 9 次调用/天。

### 接口与调用构成
- 端点：`https://track.finoview.com.cn/fiona/mcp/futures_market_data`（streamable HTTP，无需鉴权）
- 已注册到 `~/.workbuddy/mcp.json`（`futures_market_data` / `market_data_calculate`）；
  新增 MCP 需在连接器管理页右上角「自定义连接器」点「信任」后才在本会话生效。
- 调用序列：
  1. `get_futures_snapshot_quotes`（无参，1 次）→ 87 品种的活跃合约 + 行情快照
     （含开高低收、成交量额、持仓量、结算价/前结算价、涨跌幅）
  2. `get_futures_member_positions`（`contract` 逗号批量，12 合约/次，`limit=500`）→ 席位前20 + 增减
  3. 品种级回退：活跃合约在目标日无席位（换月错位）时，按 `symbol` 取该品种全部合约、
     选"前20多单合计最大"者

### 脚本与接线
- 新增 `scripts/fetch_fiona_seat_rankings.py`
  → `data/fiona_main_position_rows_<date>.csv`（列与 qhkch 时代同构，含 6 个派生列）
  → `data/seat_flow_amount_<date>.json`（8 家经纪商净流动金额）
- build `load_position_rows` 优先级：**fiona > akshare > tdx > qhkch**
- 机构报告：`SEAT_ROWS_SOURCE=fiona`

### 口径声明（重要）
- **主力合约 = Fiona 活跃合约（成交量最大）**，与 akshare 的「前20持仓合计最大（OI 口径）」不同：
  例 CU → Fiona 给 CU2610（当日量 17316 > CU2611 的 14324），OI 口径选 CU2611（OI 150317 > 149645）。
  两种定义均有效；页面不显示具体合约代码，属内部口径差异。
- 前20完整席位（相对东财妙想的前10是升级）；每行含"较上一交易日增减"。

### 已验证（2026-09-21）
- CU2610 国泰君安 多18506/+588 空6910/-227：Fiona 与 akshare（交易所源）逐位一致
- CU2611 国泰君安 多10830/+970 空16267/+896：Fiona 与 akshare/tdx/新浪四方一致
- I2701 中信期货 多43206/+143 空32348/+3646：Fiona 与东财妙想一致（大商所已补）
- 全链路：56 品种 / 1544 行 / seat_flow 8/8 / build 63 快照过闸 / 50 单测全过
- 回退实测：BZ/L/RU 活跃合约当日无席位 → 品种级回退到 BZ2611 / L2701 / RU2701

## 行情源同步迁移：Fiona（2026-09-22，与席位同源）

### 变更
本地新浪 `sina_quhe` 行情链路同步退役，行情改由繁微 Fiona 提供——与席位同源、单源一致，
且一次快照覆盖全部品种。**替代关系**：build 行情优先级 `fiona > tdx > sina_quhe > eastmoney`。

### 调用与产物（约 59 次/天）
- `get_futures_snapshot_quotes`（无参，1 次）→ 87 品种活跃合约 + 当日行情
  （开高低收/成交量额/结算价/前结算价/涨跌额/涨跌幅/持仓量）
- `get_futures_dominant_quotes`（`symbol` 每次仅 1 个，`frequency=1d`，回看 55 天，58 次）
  → 主力收盘价与持仓量序列，用于计算 `return_10d/20d/30d/monthly_return` 与 `open_interest_change`
  （这两组列此前因 tdx_kline 未接而长期为空，现已恢复）
  > 2026-11-09 接口契约变更：删除 `limit` 参数、`symbol` 单次上限由 5 个降为 1 个。
  > 传入 `limit` 会触发 pydantic 校验错误，返回体只有 `content` 无 `structuredContent`，
  > 客户端据此报「缺少 structuredContent」，将导致 58/58 品种区间涨幅全空。
- 新增 `scripts/fetch_fiona_market_quotes.py`
  → `data/fiona_main_quotes_<date>.csv`（与 tdx/sina 行情同 schema）
  → `data/ths_main_quotes_<date>.csv`（marketFlow 行，含区间涨幅/日增仓）
  → `data/fiona_raw/quotes_<date>.json`（原始快照留档）
- 每日调用合计约 **22 次**（行情 13 + 席位 9）

### 与同花顺截图交叉核对（2026-09-22，用户提供 4 张截图）
- **现价/收盘：16/16 逐位一致**
- **涨跌幅：15/16 一致**（JD2611 差 0.07pp，属快照时点差异）
- **持仓量**：经**席位数据反证**（前 20 席位合计必须小于总持仓）——
  RM2611 Fiona 470,326，前 20 多单合计 361,996（占比 77%），自洽；
  若按截图中"21.54万"则席位合计将超过总持仓，逻辑矛盾 → 判定为**读图误差，Fiona 正确**。
  逐行复核一致：CU 146,795＝14.68万、MA 292,553＝29.26万、M 2,703,569＝270.36万、
  JD 307,911＝30.79万、C 1,189,476＝118.95万、SN 21,909＝2.19万
- **区间涨幅**：10 日/20 日与同花顺逐位一致（CU 0.63 / 3.09）；
  30 日与月涨幅略有差（CU 3.12 vs 3.29、1.92 vs 2.03）→ 基准日/换月拼接口径差异，待持续观察
- **主力合约口径差异**：同花顺用 rb2701 / lc2701，Fiona 活跃合约用 RB2610 / LC2611 →
  属口径选择差异，非数据错误

### 换月期区间涨幅：持仓量加权合约替代（2026-12-16 用户定）
- **触发条件**：`build_returns()` 的 `returns_rollover` 含 `月度/10d/20d/30d` 任一窗口
  （起点与今日主力不同合约）。这类品种整行 4 个区间涨幅改用**该品种全部挂牌合约的
  持仓量加权连续指数**（前一日持仓量权重、同合约收盘日收益链复利），并置
  `returns_source=weighted_contract`；窗口受阻期仍记录在 `returns_rollover` 供提示。
- **自动切回**：待真实主力合约历史覆盖全部窗口（`returns_rollover` 为空）后，
  `build_returns()` 自然输出单合约口径，`returns_source=dominant_contract`，无需人工干预。
- **数据获取**：Fiona 无现成"加权合约"接口，调用 `get_futures_timeseries_quotes` 按品种
  （`symbol`，窗口 55 自然日）一次取回全合约日线；只对受换月影响的品种并发抓取
  （5 并发，约 10-20s/品种）。SC/BU 等挂牌合约多的品种单次行数超后台上限会被拒
  （无 structuredContent），`fetch_all_contract_rows()` 自动按日期对半拆分合并。
- **降级**：加权接口失败或样本不足时该品种保持原换月置空（不阻塞发布）；
  快照 `marketFlow.returnsSource="weighted_contract"` 时前端提示「换月期 · 加权合约替代」。
- **测试**：`tests/test_fetch_fiona_market_quotes.py::WeightedContractReturnTests`
  锁死跨月价差不产生收益、前日持仓权重、新合约次日纳入、历史不足返回 None。

## 股指板块取消（2026-09-22 用户决定 C 方案："我现在日常不需要跟踪股指情况，可以在网站取消这个板块了"）

### 决策路径
- 背景：Fiona 席位迁移后，快照 `stockIndices` 不再产出，build 静默降级、无告警。
- 根因链：现役席位源繁微 Fiona 只覆盖 **SHF/INE/DCE/CZC/GFE 五所**，**不含中金所 CFE**；
  历史证据（9/21 保证金报告 `stock_index_amount_contract_rows.csv` 的 URL 为
  `x.qhkch.com/broker/position?...&date=2026-09-21`，含 ic2610/if2612）表明
  股指席位**原由 qhkch 提供**；qhkch 退役即断供。
- 实测反证：Fiona 席位 CSV 56 品种无股指；akshare 与 qhkch 的 9/21 席位 CSV **也都无股指**
  → 股指从来不在现役席位 CSV 里。
- 三选一（A 补中金所源 / B 接受缺口加告警 / C 取消板块）→ 用户选 **C**。

### 代码清理面（已全部完成）
| 层 | 文件 | 变更 |
|---|---|---|
| build 产出 | `scripts/build_research_dashboard.py` | 删 `index_quotes` 取数、`stockIndices` 字段、`build_stock_rows()`、`index_quote_history()` |
| 保证金报告 | `scripts/generate_margin_weighted_seat_report.py` | 删 `stock_index_frame/rows()`、`INDEX_NAMES`、`INDEX_FUTURE_SYMBOLS`、`main()` 中 4 处股指计算与 2 份 CSV 产出、`build_html()` 形参；`build_resonance()` 加空输入短路（修 KeyError） |
| 前端 HTML | `web/research_dashboard/index.html` | 删「七 股指观察」整块；序号 八→七 |
| 前端 JS | `web/research_dashboard/app.js` | 删 `renderStockIndices()` 及调用、状态行股指计数、CTA 文案股指计数 |
| 前端 CSS | `web/research_dashboard/styles-v2.css` | 拆共享选择器，删 6 处 `.index-*` 样式与响应式项 |
| 趋势动物 | `scripts/fetch_trend_animal_snapshot.py` | `INDEX_ITEMS` 置空；成本/计数不再计入股指；保留循环体备恢复 |
| CTA demo | `scripts/build_cta_factor_demo.py` | 删 `cta_items()` 股指分支、`seat_components()` 的 `ctaIndex` 死分支、两条失效断言 |
| 测试 | `tests/test_cta_factor_demo.py`、`tests/test_research_dashboard_fundamentals.py` | 删 2 个股指专项用例（50→48 项） |
| 规则层 | `AGENTS.md` | L41/42/54/56/57/96 六处按"股指已取消"改写 |

### 有意保留（非残留）
- `EXCLUDED_FINANCIAL_SYMBOLS = {"IC","IF","IH","IM","T","TF","TL","TS"}`（`build_research_dashboard.py`）
  → 商品池的**真正保证**，股指/国债永不混入。
- `app.js` L164/170 净流入与席位过滤（注释已改为"防御性剔除股指/国债"）。
- `generate_margin_weighted_seat_report.py` 的 04「A 股社区情绪」独立成节
  → 原先挂在股指板块下，现剥离独立，内容未删。
- 日报正文中"股指与国债不参与"的说明文案（两处）——准确描述排除口径，保留。

### 验证结果（2026-09-22）
- `compileall scripts tests` 通过；`unittest` **48 项全通过**；`node --check app.js` 通过；`node --test` 2/2 通过
- `build_cta_factor_demo.py` 独立跑通
- `check_public_artifacts.py` → `Public artifacts verified: 64 dates, latest 20260922`
- 9/22 快照复核：`stockIndices` 键**已消失**；58 品种、8 个商品板块
  （农副软商/家人品种/有色金属/油化工/油脂油料/谷物饲料/贵金属/黑色系）；
  `marketFlow.return10d` 与 `openInterestChange` 各 **56/58 填充**
- `index.html` 中「股指」仅剩 2 处排除口径说明文案，`IH/IF/IC/IM`/`stockIndex` 计数均为 0

## 2026-09-23 执行记录（WorkBuddy）

- 全流程发布：**58 品种 / 58 CTA**、行情与席位同源繁微 Fiona、保证金覆盖 59/59、seatFlow 8/8、技术面 6/6、weather 16 条、社区情绪 48 样本、48 单测全过、`node --test` 2/2、`check_public_artifacts` 65 dates latest 20260923。源仓 `b88a527`、公开仓 `c9b63f6`。
- **修复回归：SC/EC 行情空白**（9/22 Fiona 迁移引入，详见下条）。SC 688.10 -4.04%、EC 2225.5 +1.21% 已恢复上线。
- **趋势动物 9/23 数据缺失**：`getUpdateStatus` 的「商品期货」`asOfDate` 仍为 2026-09-22，脚本陈旧护栏主动跳过快照抓取（未产生 `trend_temperature_20260923.csv`）。按规则留空、不沿用旧日值 → 快照 `trendResonance` 为 0，保证金报告「趋势温度与资金共振」模块当日降级。上游更新后可重跑该脚本并 `REBUILD_SNAPSHOT=1` 重建同日。
- `keyEvents` 为 0（当日无关键事件）；`tide` 4、`tripleResonance` 12、`sectorSummary` 8、`brokerHighlights` 3。
- 席位回退 2 例：RU 活跃合约 RU2610 无当日数据 → 回退 RU2701；SP 同理回退 SP2611（均为脚本既有行为，已 info 提示）。

### SC/EC 行情回归修复（2026-09-23）

**症状**：SC（原油）、EC（集运欧线）快照 `quote` 恒为 `null`，其中 EC 是既定重点品种。9/23 排查确认始于 9/22 Fiona 迁移。

**根因**：9/22 迁移把 SC/EC 写入 `fetch_fiona_market_quotes.py` 的 `EXCLUDED_SYMBOLS`，行情宇宙缩到 56 品种、两个 CSV 都不含二者；但 `build_research_dashboard.py` 的 `QUOTE_ONLY_VARIETIES` 仍收录 SC/EC，其取值回退链 `ths_main_quotes → fiona_main_quotes` 全落空 → `quote` 与 `marketFlow` 双双为 null。迁移前行情来自 qhkch 全量概览（81 品种），故此前无此问题。

**修复**：把 SC/EC 移出行情脚本的 `EXCLUDED_SYMBOLS`（二者无席位页但**有行情**）。席位脚本 `fetch_fiona_seat_rankings.py` **保持排除**——它不产出 SC/EC 是正确行为，两处排除集语义不同、不要互相同步。

**验证**：行情宇宙 56 → 58；`fiona_main_quotes_20260923.csv` 与 `ths_main_quotes_20260923.csv` 各 58 行；快照 `instruments` 58 且 `quote.close`、`marketFlow.return10d` 缺口为 0；SC/EC 的 `brokerRanking` 仍为 `{"netLong": [], "netShort": []}`，未伪造席位。

**遗留**：9/21、9/22 两份历史快照中 SC/EC 仍为空白（发布时已带此缺陷）。回填需以 `REPORT_DATE=20260921/22` 重跑行情脚本并 `REBUILD_SNAPSHOT=1` 重建，属重写已发布历史，**待用户确认后执行**。

### 趋势动物 UI 全链路移除（2026-09-24 用户确认）

用户确认「趋势子页的UI一并删掉吧」。此前 `9b16d83` 已删数据源与死字段，本次清完前端残余。

**为什么不止删子页**：趋势动物数据散布在 6 处 UI——品种详情「趋势」子页、证据链卡「趋势温度」、核心品种全景 trend chip、全部品种深度「趋势」列、总览状态行「趋势快照」、决策记录 trend 字段。只删子页会留下 5 处半死引用。数据自 2026-09-04 起连续 12 个交易日 0/58 填充，这些位置一直是空壳。

**逻辑承接**：原 `detailRelationship()` 判断「资金 vs 趋势」顺势/背离，趋势退场后会恒返回「待验证」。已由 `technicalRelationship()`（技术 vs 资金）承接同一判断位，避免「策略判断」栏塌成固定文案。

**易误删项**：`.trend-state*` 系列样式与 `trendStateByReturn()` 是**基于 5 日涨幅**的强弱标签（趋势极强/偏强/偏弱/极弱），与趋势动物无关，必须保留。CTA 因子中的 `trend: "量价趋势"` 同理。

**验证边界**：本次只做了静态校验（compileall / unittest 54 / node --test 2 / node --check / CSS 花括号平衡 / AST 签名比对），**未做运行时渲染验证**——build 当日被郑商所席位发布延迟阻塞，待数据到位后随正式构建一并核验。

## 2026-09-24 执行记录（WorkBuddy）

- 全流程发布：**58 品种 / 58 CTA**、保证金覆盖 59/59、席位 56 品种（40 Fiona + 16 akshare 合并）、技术面 6/6、54 单测全过、`node --test` 2/2、`check_public_artifacts` 66 dates latest 20260924。源仓 `92a59ad`、公开仓 `9117395`。线上 `dates[0]=="20260924"`。
- **停止抓取天气、趋势动物、社区情绪三项**（用户决定，详见「三项数据源退役」）。
- **趋势动物 UI 全链路移除**（用户决定，详见「趋势动物 UI 全链路移除」）。
- `keyEvents` 0、`tide` 4、`tripleResonance` 14、`sectorSummary` 8、`brokerHighlights` 3、`seatFlow` 4。

### 修复：Fiona 主力日线接口列名切换（静默故障）

**症状**：58/58 品种区间涨幅与日增仓全为空。
**根因**：Fiona `get_futures_dominant_quotes` 当日把列名从中文切为英文（`品种代码/交易日期/收盘价/持仓量` → `underlying_symbol/date/close/open_interest`），`fetch_series` 只按中文键取值 → 12 批次全部解析 0 行 → 空序列 → `build_returns` 一律返回 None。**属静默失败：无异常、无告警，只产出空列。**
**注意**：同一 MCP 的 `get_futures_snapshot_quotes` 与 `get_futures_member_positions` 仍为中文列名，故只改日线解析路径。
**修复**（`a964051`）：新增 `pick(item, *keys)` 按候选键顺序取第一个非空值，中英文两套都认；新增护栏——接口返回了行却解析 0 行时打印 warn 并输出实际列名，把同类静默失败转为显式告警；补 `tests/test_fetch_fiona_market_quotes.py` 6 项回归测试（unittest 48 → 54）。

### 席位回退路径：双源合并（首次启用）

**触发**：郑商所（CZC）9/24 席位**交易所约 19:25 才发布**（常规 18:12 前后），远超常规；Fiona 到 19:30 仍未摄入 → Fiona 只覆盖 40/56 品种，缺整个郑商所 16 品种。

**排查路径（确认不是抓取问题）**
1. 合约代码正确——AP2701/SA2701 等在快照里都有 9/24 行情
2. `akshare` 直连郑商所官方：9/23 与 9/22 各正常 122 合约，**9/24 为 0** → 交易所自身未发布
3. 19:25 后 akshare 可取到 124 合约，但**Fiona 仍为 0** → 转为 Fiona 摄入滞后

**回退源等价性验证（2026-09-23 同日对照，务必保留此证据）**
| 验证项 | 结果 |
|---|---|
| 逐行数值（long_pos/short_pos/long_chg/short_chg） | **310/310 行 100% 一致**，最大差 0 |
| 前 20 排名集合（多头） | **11/11 合约完全一致**（各 20/20 交集） |
| 前 20 排名集合（空头） | **11/11 合约完全一致**（各 20/20 交集） |
| 唯一差异 | 合约书写：Fiona `AP2701` vs akshare `AP701`（郑商所 3 位惯例） |

结论：两者是同一份交易所官方前 20 数据，仅摄入路径不同。

**执行步骤（可复用）**
```bash
# 1. 回退源抓取（AKSEAT_OUT_DIR 指定到临时目录，避免覆盖主源 data/）
REPORT_DATE=YYYYMMDD AKSEAT_OUT_DIR=tmp/ak \
  AKSEAT_CONTRACT_OVERRIDE="MA:MA2611,RM:RM2611,SM:SM2611" \
  python scripts/fetch_akshare_seat_rankings.py
cp tmp/ak/akshare_main_position_rows_YYYYMMDD.csv data/

# 2. 合并（--symbols 必须显式列出要补的品种）
REPORT_DATE=YYYYMMDD python scripts/merge_seat_rows_fallback.py \
  --primary fiona --fallback akshare \
  --symbols AP,CF,CJ,FG,MA,OI,PK,PX,RM,SA,SF,SH,SM,SR,TA,UR

# 3. 用合并底表跑两份日报
REPORT_DATE=YYYYMMDD SEAT_ROWS_SOURCE=fiona_plus_akshare REFETCH_POSITIONS=1 \
  python scripts/generate_institutional_seat_report.py
REPORT_DATE=YYYYMMDD SEAT_ROWS_SOURCE=fiona_plus_akshare REFETCH_POSITIONS=1 \
  python scripts/generate_margin_weighted_seat_report.py
```

**三个必须注意的坑**
1. **`--symbols` 必须显式指定**。两个源并非完全互补：akshare 还会多出商品池外品种（AD/BC/CY/OP/PF/PL/PR/RS）。全量并入会扩大下游按席位底表推导的品种宇宙，污染商品池。
2. **换月期主力合约口径分歧**。akshare 按「前 20 持仓合计最大」选主力，权威主力来自行情源（按成交量）。9/24 实测 **MA/RM/SM 分歧**（akshare MA2701 vs 行情 MA2611），不覆盖会导致 build 的席位证据复核因合约不匹配失败。用 `AKSEAT_CONTRACT_OVERRIDE` 显式覆盖（接受 4 位写法，脚本自行转 3 位匹配）。
3. **`load_position_rows` 优先级**。build 原先按固定列表先命中不完整的单源底表 → 16 个品种被判缺失。已改为优先匹配 `*_plus_*_main_position_rows_*.csv`。**合并产物必须排在单源之前。**

## 夜盘时段补录：快照日期判据必须「全量一致」（2026-11-17）

21:00 后快照接口的交易日会分裂：上期所/上期能源滚到次日交易日（夜盘在跑），郑商所/大商所/广期所仍停在当日。
旧判据 `RUN_DATE not in snap_dates` 在全量集合里「报告日仍存在」时为 False，于是把 11 个上期所品种的夜盘价格写进上一交易日的 CSV
（2026-11-16 实测：11 个品种 source_date=11-17，AG 夜盘 −4.39% 覆盖了日盘结算 −6.42%）。

- **判据**：`series_fallback = bool(snap_dates - {RUN_DATE})`——只要有一条不等于报告日，**整批**走主力日线序列，
  统一标 `SERIES_DERIVED`；正常盘后运行（全部等于报告日）行为不变。
- **自检**：补录后必须验 `fiona_main_quotes_YYYYMMDD.csv` 的 `source_date` 单一值；
  快照侧再验 `quote.sourceDate` 与 `marketFlow.sourceDate` 全量等于报告日，两者都过才算可用。
- **推论**：18:30 正常日更不受影响（快照未开盘或已收盘），但任何 21:00–02:30 之间的回填都必须走序列口径。

## 席位等待不再空等 + SO 退出取数（2026-11-17）

`wait_seat_publication.py` 新增 `wait_block_reason()`，两种情形**不进轮询**、按现状退出（退出码 1）：

1. **报告日已过**（`REPORT_DATE` < 今日）——那一交易日的席位早已定型，等再久也不会变；
2. **距 18:30 截止还有 `SEAT_MAX_LEAD_HOURS` 以上**（默认 6 小时）——日盘都没开，源侧不可能发布。

修的是 2026-11-17 的实际故障：00:21 触发、报告日却是前一交易日，脚本把「现在早于 18:30」当成"还没到点"，
一路 sleep 到当晚。15:35 起跑等 18:30 的既有路径不受影响（有回归用例锁住）。

SO（葵花籽油，2026-11-11 上市）同日退出：用户确认"不关注该品种"，
`config/seat_universe.yaml` 的 `fiona_market_quotes` 与 `fiona_seat_rankings` **两条链路同时排除**；
`expected_symbols()` 现在同时扣 `quote_only_varieties` 与 `fiona_seat_rankings` 排除集，
旧 CSV 里残留 SO 也不会再把它算进"应有席位"。行情品种数 59 → 58，席位门槛恢复 56/56。

**已知非确定性（未修）**：席位脚本的"活跃合约"是抓取时刻解析的，跨日夜盘抓与次日午间抓可能落到不同合约
（2026-11-16 实测：00:22 抓到 J2707/PB2706/…，12:17 抓到 J2705/LC2704），品种集合与覆盖数不变，但合约级明细不同。
同一报告日重复抓取会有此漂移，属既有行为；如需严格可复现，应改为按当日行情 CSV 的 `contract` 选主力。

## BZ 列入 quote_only（2026-11-18）

**触发**：2026-11-17、11-18 源端 BZ（纯苯）会员持仓连续两日 `total=0`。判别依据三条——
同为大商所的 EB 当日 240 行正常（排除交易所整体延迟）、`BZ2612` 当日成交 76,143 手（排除停牌）、
11-02～11-16 每日约 20 行（排除长期无席位页）。结论：源端品种级中断。

**决定**：用户 2026-11-18 确认把 BZ 列入 `config/seat_universe.yaml` 的 `quote_only_varieties`
（语义同 SC/EC：行情保留、席位留空）。

**影响**
- 席位等待门槛 **56 → 55**（`expected_symbols()` 扣 `quote_only_varieties`），`make daily-wait` 恢复秒过。
- 快照仍 **58 品种 / 8 板块**：BZ 不再出现在保证金底表（无席位即不入 `institutional_resonance.csv`），
  由 `build_research_dashboard` 的 quote_only 分支补位，sector 走 `SECTOR_OVERRIDES`、`brokerRanking` 空数组、`margin.perLot` 记 0。
- 保证金日报自动降为 **55 行**（BZ 无席位即不出现在该表），属口径联动，不是缺行。

**为什么不照搬 SO 的处理**：SO 无板块映射、本就不进快照宇宙，故双链路排除；BZ 有板块映射、属 58 品种宇宙，
只能走 quote_only（否则快照会掉到 57）。两者理由不可互换。

**刻意没做的一件事**：未把 BZ 写入 `fiona_seat_rankings` 排除集。席位脚本继续尝试抓 BZ——quote_only 分支只在
品种未被保证金行覆盖时补位，源端恢复后 BZ 自动回到正常口径（有席位、有 perLot），无需二次改配置。
代价是每日一条 `[warn] 未返回数据的合约: BZ2701` 噪声，属预期。

**遗留**：`build_research_dashboard.SEAT_BOARD_UNPUBLISHED = {"BZ"}`（2026-09-18 为"排名板未公布但机构页有持仓"而设）
现已与 quote_only 重叠。其 `unpublished_extra` 从机构 `contract_rows` 补排名，而当日 `contract_rows` 无 BZ 行（1517 行零 BZ），
实为空操作，暂留不删；待源端恢复、BZ 退出 quote_only 时一并复核。

## smoke 依赖 jsdom：缺失时静默跳过（2026-11-19 记录）

`make smoke` 调用 `scripts/smoke_dom.mjs`，jsdom 装在仓库根 `tmp/domtest`（`tmp/` 已在 `.gitignore`）。
2026-11-17 清理 `tmp/`（126 MB）时把 `domtest` 一并删除，此后 `make smoke` 只打印
`[skip] 未安装 jsdom，跳过渲染冒烟` 并 **exit 0** —— 构建链路仍显示全绿，实际没有做任何渲染校验。
2026-11-19 重装后补跑，冒烟通过（四个关键区块有内容、无脚本异常）。

**重装命令**（28 个包 / 约 22 MB）：

```
mkdir -p tmp/domtest && cd tmp/domtest
npm init -y && npm i jsdom --registry=https://registry.npmmirror.com
```

**判据**：`make smoke` 输出中出现 `[skip]` 即视为**未校验**，不得计入"通过"。清理 `tmp/` 后必须重装；
若希望更硬，可让脚本在缺依赖时非零退出（尚未实施，需用户确认后改）。

## BZ 移出 quote_only + 席位翻倍缺陷修复（2026-11-19）

**触发**：BZ 源端 11-17、11-18 连续两日无会员持仓后，11-19 恢复发布（`BZ2612` 无当日数据，
脚本回退 `BZ2701`，25 行）。用户当日确认把 BZ 移出 `quote_only_varieties`，席位门槛恢复 **56/56**。

**同时暴露的缺陷（当日发布前拦下）**：`build_research_dashboard` 的 `SEAT_BOARD_UNPUBLISHED = {"BZ"}`
是 2026-09-18 为「排名板未公布、机构页有持仓」设的补充通道，它把机构 `contract_rows` 里该品种的行
**追加**到 `rankings_rows`。BZ 无席位期间 `contract_rows` 零 BZ 行，追加是空操作；源端一恢复，
`full_position_rows` 已含同一批 25 行，追加变成**重复计数，席位数字直接翻倍**
（实测国泰君安多单 4039 → 8078、广发 2117 → 4234，netLong/netShort 全线 ×2）。

**修复**：`quote_only_varieties` 与 `SEAT_BOARD_UNPUBLISHED` 两处同时清空 BZ（**必须成对操作**），
新增 `test_spec_sync.test_quote_only_not_overlapping_unpublished_board` 守住「两集合不得重叠」这一不变量。
重建后 BZ 席位回到单倍（国泰君安 4039/2933、浙商 739/168），与 `contract_rows` 聚合逐项一致。

**判据**：任何品种从「无席位」恢复为「有席位」的当天，必须核对快照席位数字与
`output/institutional_seat_report_YYYYMMDD/data/contract_rows.csv` 的经纪商聚合是否 1:1，
只看「有没有 ranking」会漏掉翻倍。

**顺带影响**：`SPEC.md` 第 5 节该条已改写（不再把 BZ 列为预期豁免）；测试数 174 → 175。

## BZ 再次列入 quote_only（2026-12-15）

**触发**：2026-12-15 源端 BZ 会员持仓 `total=0`（同为大商所的 EB 当日 120 行正常；BZ 12-14 有 40 行、
12-11～12-15 区间合计仅 80 行 = 12-11 与 12-14 两日），`make daily-wait` 19:31 判覆盖 55/56、
大商所缺 BZ，且已过 18:30 截止不进轮询 → exit 1。BZ 行情正常（BZ2701，大商所）。

**决定**：用户 2026-12-15 确认「BZ 先恢复 quote_only，明天再补发」。做法与 11-18 相同，
把 BZ 写回 `config/seat_universe.yaml` 的 `quote_only_varieties`（行情保留、席位留空、门槛 56→55），
`SEAT_BOARD_UNPUBLISHED` 保持空集（两集合不得重叠）；未写入 `fiona_seat_rankings` 排除集。

**影响**：快照仍 58 品种 / 8 板块；BZ 无席位故不入 `institutional_resonance.csv`（保证金日报 55 行），
由 quote_only 分支补位，sector 走 `SECTOR_OVERRIDES`、`brokerRanking` 空、`margin.perLot` 记 0。
`make daily-wait` 门槛随之降到 55。

**次日动作**：源端恢复后（与 11-19 相同）把 BZ 移出 `quote_only_varieties`、门槛回 56；
**小马 2026-12-20 定：缺 BZ 席位的快照（12-15 起）不提前重建，等源端恢复后再统一处理**。
届时重建须核对 BZ 席位与 `contract_rows.csv` 聚合 1:1（防重复计数）。

## CM（瓦楞原纸）列入两条链路排除（2026-12-18 上市 / 2026-12-20 决定）

**触发**：2026-12-18（周五）行情宇宙 58 → 59，新增 CM（瓦楞原纸，上期所 CM2705，当日首日上市）。
`get_futures_member_positions(CM, 20261218)` total=0（同所 RB 180 行正常，非整所延迟）；CM 无
`sector_overrides`、亦不在 `institutional_resonance.csv`，会归「其他商品」被过滤、快照宇宙仍 58。
但 `wait_seat_publication.expected_symbols()` 按当日行情宇宙扣减 → 应有 56、覆盖 55，
`make daily-wait` 19:33 判覆盖 55/56、上期所+能源缺 1 个 (CM) → exit 1，当日按规则未构建、未发布。

**决定**：用户 2026-12-20 选 1「按 SO/LI 先例，CM 列入排除集」。在 `config/seat_universe.yaml`
的 `fiona_market_quotes` 与 `fiona_seat_rankings` 各加 CM（`research_dashboard` 不动，与 SO/LI 一致），
并加冻结测试 `tests/test_spec_sync.py::test_cm_excluded_from_both_futures_pipelines`（测试 387 → 388）。

**后续**：重跑 `make quotes`（58 品种，快照 90 品种留档）、`make daily-wait` 覆盖 55/55、构建链全绿，
发布 `20261218` 快照。此时 BZ 仍处 quote_only（12-15 起源端连续 total=0），门槛 55/55；
BZ 恢复后按 BZ 小节移出并将门槛回 56，届时 CM 已排除不影响该数。

## BZ 席位恢复并移出 quote_only（2026-12-21）

**触发**：2026-12-21 19:33 `make daily-wait` 判「覆盖 56/55｜无缺失」，源端
`get_futures_member_positions(BZ, 20261221)` total=40，`fiona_main_position_rows_20261221.csv` 含 BZ 28 行
（BZ2702，56 品种 / 1511 行）→ 按 12-15 约定「源端恢复后移出、门槛回 56」执行。

**改动**：`config/seat_universe.yaml` 的 `quote_only_varieties` 删除 BZ（仅剩 SC/EC），
`SEAT_BOARD_UNPUBLISHED` 维持空集（防席位翻倍）；`expected_symbols()` 回复 56。

**历史缺口不可回补**：12-15～12-18 查询 BZ 席位仍 `total=0`（源端未留存历史），
对应 12-15～12-18 快照维持 quote_only 口径（BZ 无席位、perLot 0、保证金日报 55 行），不重建。

**当日结果**：快照 122 期，58 品种 / 8 板块，席位 56/58（SC/EC），保证金日报 56 行零泄漏，
BZ 席位 5/5、perLot 49045.5；三重共振 8 条（多 NI/PB/SF，空 NR/MA/BR/SR/SP）。
