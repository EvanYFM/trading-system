# trading-system 日更一键化（2026-10-03，重构路线⑤）
#
# 常规日（Fiona 主源）：
#   make daily                       # 今天
#   make daily REPORT_DATE=20260930  # 指定报告日
# 郑商所席位源侧发布延迟时（双源合并回退，见 docs/daily-data-update-handoff.md）：
#   make daily-merge REPORT_DATE=YYYYMMDD \
#     AKSEAT_CONTRACT_OVERRIDE="MA:MA2611,RM:RM2611,SM:SM2611"
#   （merge 的 --symbols 补充品种清单为郑商所侧 16 品种，人工核对后运行）
#
# 交易所发布延迟时先等席位（2026-10-13 用户定：默认 18:30 截止，只差一所可宽限 60 分钟）：
#   make quotes            # 先产出当日行情 CSV，等待脚本据此判定交易所归属
#   make daily-wait        # 等到齐；超时退出码 1，再跑 make seats reports dashboard
#   # 自定义：make daily-wait SEAT_DEADLINE=19:00 SEAT_GRACE_MINUTES=30
#
# 只跑校验：
#   make test && make artifacts
# 已有目标日快照默认拒绝覆盖；确需修订先比对差异再 REBUILD_SNAPSHOT=1 make dashboard
#
# 发布（同步部署仓 + Pages 验证）仍按 AGENTS.md 的 agent 流程执行，不进 Makefile。

PYTHON ?= python3
REPORT_DATE ?= $(shell TZ=Asia/Shanghai date +%Y%m%d)
# 公开部署仓本地检出（勿写死为 ../futures-workstation——该名从未存在）
DEPLOY_DIR ?= ../futures-workstation-deploy2
SEAT_ROWS_SOURCE ?= fiona
AKSEAT_OUT_DIR ?= tmp/ak

.PHONY: help daily quotes seats technical context metals ec reports backtest dashboard test smoke artifacts history-local \
        daily-merge akseats merge daily-wait

help:
	@grep -E "^#   (make|已|发布|只跑)" Makefile | sed 's/^#   //'

daily: quotes seats technical context metals ec reports backtest dashboard test smoke artifacts
	@echo "== daily $(REPORT_DATE) 完成：产物在 output/research_dashboard =="

quotes:
	REPORT_DATE=$(REPORT_DATE) $(PYTHON) scripts/fetch_fiona_market_quotes.py

# 贵金属内外盘价差（2026-10-26 审计建议，仅黄金白银）。
# 依赖 Yahoo + 中行折算价，任一不可得时脚本内部降级为空表，不阻断日更。
metals:
	-REPORT_DATE=$(REPORT_DATE) $(PYTHON) scripts/fetch_metal_international.py

seats:
	REPORT_DATE=$(REPORT_DATE) $(PYTHON) scripts/fetch_fiona_seat_rankings.py

technical:
	REPORT_DATE=$(REPORT_DATE) $(PYTHON) scripts/fetch_eastmoney_technical_snapshot.py

context:
	REPORT_DATE=$(REPORT_DATE) $(PYTHON) scripts/fetch_research_dashboard_market_context.py

reports:
	REPORT_DATE=$(REPORT_DATE) SEAT_ROWS_SOURCE=$(SEAT_ROWS_SOURCE) \
		$(PYTHON) scripts/generate_institutional_seat_report.py
	REPORT_DATE=$(REPORT_DATE) SEAT_ROWS_SOURCE=$(SEAT_ROWS_SOURCE) \
		$(PYTHON) scripts/generate_margin_weighted_seat_report.py

# 欧线观察（2026-12-25）：官网 SCFIS/准班率 + Drewry 公开摘要 + Fiona 逐合约行情；软失败不阻断主站
ec:
	-REPORT_DATE=$(REPORT_DATE) $(PYTHON) scripts/fetch_ec_observation.py

dashboard:
	REPORT_DATE=$(REPORT_DATE) $(PYTHON) scripts/build_research_dashboard.py

test:
	$(PYTHON) -m unittest discover -s tests -p "test_*.py"
	node --test tests/journal-sync.test.js
	node --check web/research_dashboard/app.js

# 渲染冒烟：用 jsdom 真跑页面并遍历所有视图。
# node --check 只查语法，抓不到作用域/名称错误（2026-11-06 ctaRow 事故）。
# 只读穿透默认不落盘历史快照；本地预览历史前跑这个把全量取回来（用完可删）
history-local:
	$(PYTHON) scripts/materialize_history.py

# 信号业绩：全样本 + 近期窗口，输出 output/research_dashboard/data/backtest.json
# 页面读它而不是写死数字（2026-11-20 审计 P0-4）
backtest:
	$(PYTHON) scripts/merge_backtest_windows.py

smoke:
	node scripts/smoke_dom.mjs output/research_dashboard

artifacts:
	$(PYTHON) scripts/check_public_artifacts.py output/research_dashboard \
		--previous-meta $(DEPLOY_DIR)/data/dashboard-meta.json \
		--fallback-root $(DEPLOY_DIR)

# ── 交易所发布延迟：等席位（需先有当日行情 CSV 判定交易所归属）──
SEAT_DEADLINE ?= 18:30
SEAT_GRACE_MINUTES ?= 60
SEAT_GRACE_MAX_UNITS ?= 1
SEAT_POLL_SECONDS ?= 240

daily-wait:
	REPORT_DATE=$(REPORT_DATE) SEAT_DEADLINE=$(SEAT_DEADLINE) \
		SEAT_GRACE_MINUTES=$(SEAT_GRACE_MINUTES) \
		SEAT_GRACE_MAX_UNITS=$(SEAT_GRACE_MAX_UNITS) \
		SEAT_POLL_SECONDS=$(SEAT_POLL_SECONDS) \
		$(PYTHON) scripts/wait_seat_publication.py

# ── 郑商所延迟回退（双源合并）──
akseats:
	REPORT_DATE=$(REPORT_DATE) AKSEAT_OUT_DIR=$(AKSEAT_OUT_DIR) \
		$(if $(AKSEAT_CONTRACT_OVERRIDE),AKSEAT_CONTRACT_OVERRIDE=$(AKSEAT_CONTRACT_OVERRIDE)) \
		$(PYTHON) scripts/fetch_akshare_seat_rankings.py
	cp $(AKSEAT_OUT_DIR)/akshare_main_position_rows_$(REPORT_DATE).csv data/

merge:
	REPORT_DATE=$(REPORT_DATE) $(PYTHON) scripts/merge_seat_rows_fallback.py \
		--primary fiona --fallback akshare \
		--symbols AP,CF,CJ,FG,MA,OI,PK,PX,RM,SA,SF,SH,SM,SR,TA,UR

daily-merge: quotes akseats merge
	REPORT_DATE=$(REPORT_DATE) SEAT_ROWS_SOURCE=fiona_plus_akshare REFETCH_POSITIONS=1 \
		$(PYTHON) scripts/generate_institutional_seat_report.py
	REPORT_DATE=$(REPORT_DATE) SEAT_ROWS_SOURCE=fiona_plus_akshare REFETCH_POSITIONS=1 \
		$(PYTHON) scripts/generate_margin_weighted_seat_report.py
	$(MAKE) technical context ec dashboard test artifacts
