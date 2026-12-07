# 商品期货工作站日更任务书

> 派工：更新期货主站，报告日 YYYYMMDD（上海交易日）。按本卡核对席位、主力合约、覆盖率和快照；按本次授权交付候选产物或发布，返回回执。

源码从本仓根目录运行。发布目标为 `EvanYFM/futures-workstation` 根站。先读 [AGENTS.md](../../AGENTS.md)、[Makefile](../../Makefile) 和[异常记录](../daily-data-update-handoff.md)，以 [seat_universe.yaml](../../config/seat_universe.yaml) 确定当期品种及豁免。环境需要 Make 兼容的 shell、Python、Node、站点依赖及可访问的数据源；`DEPLOY_DIR` 指向公开仓的本地检出，用其既有索引核对历史。

## 执行与续跑

1. 同步源码和部署仓的 main，确认中国期货交易日。盘后取数，休市记录“无需更新”。检查当日快照是否存在；补录和重建要先区分，保留原版本。以下把 YYYYMMDD 和部署仓路径换为实值。
2. 常规整链在源码根运行 `make daily REPORT_DATE=YYYYMMDD DEPLOY_DIR="/path/to/futures-workstation"`。若处在交易所席位披露窗口，先依次运行 `make quotes REPORT_DATE=YYYYMMDD` 和 `make daily-wait REPORT_DATE=YYYYMMDD`。正常截止 19:00，北京时间，仅差一个发布单元可宽限至 20:00。退出 2 先补行情，退出 1 核对超时、报告日及缺失交易所。
3. 主源为 Fiona。只在符合交接手册的覆盖缺口时用 `make daily-merge`，传入相同报告日和部署目录，按报告日行情核对需覆盖的主力合约；保持补充品种白名单。该目标执行的步骤少于 daily，逐项核实 metals、backtest 和 smoke 是否有本轮有效产物或检查；缺什么补对应 Make 目标，必要时重建受影响的候选快照。采集后中断，把同日行情、席位、合并源标记及已完成的 Make 目标记入回执。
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
