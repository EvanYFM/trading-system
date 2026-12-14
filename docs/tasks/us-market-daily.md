# 美股与美债收盘更新任务书

> 派工：更新最近一个已收盘的美东交易日，或回放明确指定的历史日。分别交付市场快照与每日研判，注明降级、数据截止时间和线上核验结果。

采集和研判脚本在本仓；前端和数据在 `EvanYFM/futures-workstation/us-market/`。[完整手册](../us-market-data-pipeline-handoff.md)给出字段契约、来源及验收清单。**默认调度北京时间周二至周六 07:00 启动采集**——这是调度时刻，不是交付时刻；管线实际耗时 7–12 分钟（取决于 Yahoo/FRED/Treasury/multpl 代理等外部源响应），**通常 07:05–07:15 完成提交、07:15 前后线上可读**。审计或巡检若要判断「是否延迟」，参照系应是「07:00 是否准点启动 + 耗时是否落在 7–12 分钟」，而不是「07:00 前是否已上线」。目标日按美东收盘及休市日判断。先在干净的部署仓检出上保留 us-market/data 的已有历史，用 Python 在源码根运行下列命令。两个入口均显式传同一输出目录。

## 执行与续跑

1. 确认行情、Treasury、FRED 等源可用；FRED 凭据按[脚本](../../scripts/fetch_us_market_daily.py)在相邻 macro-workstation 的受保护配置中读取。确认可读即可。记录源仓与部署仓基线，并检查目标日的快照、研判版本和信号记录是否齐备。
2. 正常收盘采集用 `python scripts/fetch_us_market_daily.py --out-dir "/path/to/futures-workstation/us-market/data"`。历史回放才加 `--date YYYYMMDD`，非交易日可能回退，回执记实际日期。默认已有快照会跳过；勿把规则版 calls 或存在快照当成人工研判已完成。修订时在隔离检出用 `--force`，核对差异并保留 snapshots/first/ 已有冻结版。
3. 以目标日快照生成手册要求的 cards 与 sig，保存为私有候选 JSON。运行 `python scripts/apply_us_market_calls.py --file "/path/to/calls.json" --date YYYYMMDD --out-dir "/path/to/futures-workstation/us-market/data" --strict-numbers`。**该脚本先写候选文件，再可能因数字不一致返回 4**；遇此情况保留候选、对账并重跑。检查 signal-log 中**该日期**的条目与最终 cards 相符；历史回补按日期定位。研判阶段中断可直接复用采集快照。
4. 有当时可用的观澜快照时，可填 calls.macro_frame，记录 snapshot_ref 和可验证的下一观察点；无法核实时可省略。区分未取得事件实际值和确认没有发布，用同单位预期与实际值计算 surprise。历史日按当时可用信息复盘，按手册标出不可重建字段。
5. 按完整手册 §7 验收。重点核对 breadth.date 与快照同日、广度样本及覆盖数、同日 SOFR−IORB、10Y 分解与利率日期、事件日历和油品数据。FRED 关键字段缺失按手册先修因；可选项写空值及原因。区分规则版和最终研判，检查 signal-log 的警告、正文数字和页面主要图表。
6. 仅提交 `us-market/data/**`，使用 `us-market: publish YYYYMMDD …`。快照、日期索引、更新后的信号存档及实际生成的冻结版一并核对。发布后读[线上日期索引](https://evanyfm.github.io/futures-workstation/us-market/data/dashboard-meta.json)的 `dates`，最新日看 `dates[0]`；按日期打开对应快照并在[美股页面](https://evanyfm.github.io/futures-workstation/us-market/)核对研判。历史回放保持最新日期不倒退。

## 交接回执

每阶段完结就把以下一行更新到本次任务的私有交接记录，附下一位执行者有权读取的产物链接。成功发布后可以直接引用公开版本。凭据、登录态和未经许可的原始数据留在获准环境。

```text
目标日期/截止时点＝　源码提交＝　阶段＝　输入与候选产物位置/版本＝
采集或回退缺项及观察期＝　验证（通过/失败/跳过）＝
发布（未要求/待授权/已推送/线上已核验）及提交＝　下一步命令或具体阻塞＝
```

同日接力先核对目标日期、代码版本及产物，再从首个未完成阶段继续。同一部署仓有并行提交时，在干净基线上准备变更，只暂存本站允许路径；远端前移后核对差异、重验并正常推送。已发布历史的修订单列原版本、差异及原因。发现新问题，在私有交接记录写下“来源和指标、影响日期、症状或样本、临时处置、恢复判据、修复或测试链接”；重复发生时引用原记录，公开仓只放适合公开的内容。
