# 期货工作站当前交接

唯一源码目录：`web/research_dashboard/`。公开部署仓：`EvanYFM/futures-workstation`。数据生产和交易口径遵循根AGENTS；每日操作见 [daily-data-update-handoff](daily-data-update-handoff.md)。

2026-12-22 总览 Hero P1（基于第三方 Hero 审查，经用户确认先做 P1）：构建期新增 `hero` 块（`scripts/build_research_dashboard.py::build_hero`，在 `finalize_cta_snapshot` 里 `apply_focus_scores` 之后写入）。三组核心读数＝三方净方向（summary）/ CTA 强档（score ≥+35 / ≤−35）/ 趋势资金 5 日（trendMoney.windows["5"]）；姿态句只在三者齐备时按方向给「同向/未同向/均无方向」；焦点规则固定为 `directionConflict=true` 里取 |趋势因子 − 席位因子| 最大（并列按代码升序），价位取该品种 `technical.keyLevels` 的现价上方最近压力 + 下方最近两档支撑，技术位与行情合约不同月时不给出价位。12-21 结果为 LC（趋势 +59 / 席位 −100，差 159；站上 90,000 中枢上沿 / 跌破 89,215 EMA5 看 87,084 EMA20）。原 6 张等权摘要卡取消：保证金覆盖与行情新鲜度移到页头 `#dataHealth`，内外资同向/最强净多/最强净空降为 Hero 底部一行注记。旧快照（无 `hero` 字段）走 `legacyHero()` 只列快照内已有读数，不复制焦点规则。`smoke_dom.mjs` 的摘要检查改为 `#hero`。P2 同日完成：10 个导航入口分三段（投研 5 / 复盘 2 / 站点 3），段间细线 + 段标签，始终可见不折叠；≤860px 隐藏段标签、保留分隔线并横向滑动；861–1100px 压缩间距且导航自身可横向滚动；页头 eyebrow 缩为「期货 · 盘后全景」。P3 同日完成（配色收敛，总览 + 共享页头）：红/绿只表达方向与涨跌——状态徽章改墨框（滞后=墨框加粗，不再用绿）；中性值 `--neutral` 金色改灰；朱砂只保留在 Hero 焦点卡左边框（品牌印章、键盘焦点环为功能性例外），eyebrow / 章节编号 / hero-kicker / focus-kicker / 日期 hover / 日历选中与圆点全部改墨或灰；清除硬编码琥珀告警色（`tag-warn`）与第二套红（`#A32D2D`，`recovery-hit` / `tag-hit` 改墨底反白），金属标记改灰。`tests/test_ui_convergence_20261222.py` 守门。同日续做四视图统一（品种详情 / 交易日志 / 历史回看 / 复盘导入 + CTA/子站残留）：内容区朱砂与琥珀全部改墨/灰/纸色（eyebrow 类小标题改灰、左框线改墨、选中态改墨线+paper-soft）；「发布归档」改为唯一实心墨色主按钮，普通保存改描边；草稿徽章/表单消息/删除悬停/违规告警/操作序列（开平加仓）/记录类型徽章/已执行标记不再借用红绿，记录类型改用填色区分（交易=墨底、观察=浅灰、复盘=描边）；中性金色 token `--neutral(_soft)`、`--amber(_soft)` 已无引用并删除；`.detail-stamp` 基类改中性灰。朱砂现在全站只出现在 `.hero-focus` 左边框、`.seal`、`:focus-visible`。

2026-10-12 CTA重点技术观察：仅SC/AU/AG启用增强面板。用户随后授权基于最新完整20261012快照更新三品种趋势因子及总分：AU2612趋势-62→-54/CTA20→24，AG2611趋势-82→-55/CTA-19→-8，SC2611趋势62→-33/CTA33→-18；其他行情、席位、非趋势因子和品种原值不变。用户明确选择AG沿用快照AG2611，AG2612截图仅单独分析。22:45夜盘截图归入随后交易日观察，不回填日盘。配置`config/focus_technical_observations.json`只允许精确日期/合约、已核对记录应用；构建保留覆盖逻辑，旧AU/1009研究样本不应用。流程见 [focus-technical-workflow](focus-technical-workflow.md)。公开页面不含原始账户截图。部署仓新增A股子站已同步保留。

2026-10-13完成验证：80项Python/9项Node测试通过，公开产物72个历史日期索引一致；独立复核确认仅三个CTA记录变更。重建改为先完成CTA/基线校验再原子替换快照，拒绝更新时保留旧文件。内置浏览器核对SC/AU/AG分数、白银合约分离、非重点品种无增强面板和公式展开；Chrome环境仍不可用。Windows临时目录ACL与Node子进程沙箱曾阻止测试，固定工作区临时目录并经审批以同一账户运行后通过，勿反复改测试代码绕过环境错误。下一步用户按截图清单补同交易日/同合约数据，付费接口不纳入。

2026-09-13修复：同步PUT错误不再返回成功；源/部署前端同步；历史仅构建目标日期，既有快照需显式 `REBUILD_SNAPSHOT=1` 才能替换；全部留存日期进入元数据与manifest；历史默认只预取5天；CI运行Python业务测试及JS同步测试。

权限阻塞：审计时 trading-system 与 futures-journal-data 实际公开；请求改私有被PAT管理权限不足拒绝。必须由管理员修正，不能把README中的“私有”当作真实访问控制。

历史分析口径和旧实施过程完整保留在 [归档](archive/2026-09-13-codex-handoff.md)，按需要查阅，不要每次任务全文读取。
