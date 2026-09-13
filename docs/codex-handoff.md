# 期货工作站当前交接

唯一源码目录：`web/research_dashboard/`。公开部署仓：`EvanYFM/futures-workstation`。数据生产和交易口径遵循根AGENTS；每日操作见 [daily-data-update-handoff](daily-data-update-handoff.md)。

2026-09-13修复：同步PUT错误不再返回成功；源/部署前端同步；历史仅构建目标日期，既有快照需显式 `REBUILD_SNAPSHOT=1` 才能替换；全部留存日期进入元数据与manifest；历史默认只预取5天；CI运行Python业务测试及JS同步测试。

权限阻塞：审计时 trading-system 与 futures-journal-data 实际公开；请求改私有被PAT管理权限不足拒绝。必须由管理员修正，不能把README中的“私有”当作真实访问控制。

历史分析口径和旧实施过程完整保留在 [归档](archive/2026-09-13-codex-handoff.md)，按需要查阅，不要每次任务全文读取。
