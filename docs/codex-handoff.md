# 期货工作站当前交接

唯一源码目录：`web/research_dashboard/`。公开部署仓：`EvanYFM/futures-workstation`。数据生产和交易口径遵循根AGENTS；每日操作见 [daily-data-update-handoff](daily-data-update-handoff.md)。

2026-10-12 CTA重点技术观察：仅SC/AU/AG启用增强面板。用户随后授权基于最新完整20261012快照更新三品种趋势因子及总分：AU2612趋势-62→-54/CTA20→24，AG2611趋势-82→-55/CTA-19→-8，SC2611趋势62→-33/CTA33→-18；其他行情、席位、非趋势因子和品种原值不变。用户明确选择AG沿用快照AG2611，AG2612截图仅单独分析。22:45夜盘截图归入随后交易日观察，不回填日盘。配置`config/focus_technical_observations.json`只允许精确日期/合约、已核对记录应用；构建保留覆盖逻辑，旧AU/1009研究样本不应用。流程见 [focus-technical-workflow](focus-technical-workflow.md)。公开页面不含原始账户截图。部署仓新增A股子站已同步保留。

2026-10-13完成验证：80项Python/9项Node测试通过，公开产物72个历史日期索引一致；独立复核确认仅三个CTA记录变更。重建改为先完成CTA/基线校验再原子替换快照，拒绝更新时保留旧文件。内置浏览器核对SC/AU/AG分数、白银合约分离、非重点品种无增强面板和公式展开；Chrome环境仍不可用。Windows临时目录ACL与Node子进程沙箱曾阻止测试，固定工作区临时目录并经审批以同一账户运行后通过，勿反复改测试代码绕过环境错误。下一步用户按截图清单补同交易日/同合约数据，付费接口不纳入。

2026-09-13修复：同步PUT错误不再返回成功；源/部署前端同步；历史仅构建目标日期，既有快照需显式 `REBUILD_SNAPSHOT=1` 才能替换；全部留存日期进入元数据与manifest；历史默认只预取5天；CI运行Python业务测试及JS同步测试。

权限阻塞：审计时 trading-system 与 futures-journal-data 实际公开；请求改私有被PAT管理权限不足拒绝。必须由管理员修正，不能把README中的“私有”当作真实访问控制。

历史分析口径和旧实施过程完整保留在 [归档](archive/2026-09-13-codex-handoff.md)，按需要查阅，不要每次任务全文读取。
