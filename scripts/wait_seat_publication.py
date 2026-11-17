# -*- coding: utf-8 -*-
"""等待席位源发布指定报告日的全所数据。

为什么需要（2026-10-12 事故）
--------------------------
`get_futures_snapshot_quotes` 之外，席位发布节奏由各交易所自行决定，
实测常晚到 18:00 之后。2026-10-12 于 16:21 只有上期所发布（席位覆盖 19/56），
若就此构建，宇宙会整体缩到 21 品种且所有既有门禁静默放行。

本脚本只负责"等"，不负责构建；构建侧的兜底是 build 的宇宙规模护栏
（validate_universe_not_shrunk）。

宽限规则
--------
默认在 18:30 停止。但若此刻**只差一个发布单元**（如仅大商所未发），
再宽限 SEAT_GRACE_MINUTES（默认 60，即最晚 19:30）。差两个及以上不宽限——
那种情况多半是源侧异常，等下去也不会自己好。

不空等（2026-11-17）
-------------------
两种情形不进入轮询，直接按现状退出（退出码 1）：① 报告日已过（REPORT_DATE < 今日）——
那一天的席位早已定型；② 距截止还差 SEAT_MAX_LEAD_HOURS 以上（默认 6 小时）——
日盘都没开，源侧不可能发布。此前 00:21 触发时会把 `现在早于 18:30` 当成"还没到点"，
一路睡到当晚。

发布单元
--------
上期所与上期能源中心同批发布，合并计为一个单元（SHFE）；郑商所、大商所、
广期所各自独立。

用法
----
    REPORT_DATE=20261013 python scripts/wait_seat_publication.py
    REPORT_DATE=20261013 SEAT_DEADLINE=19:00 SEAT_GRACE_MINUTES=30 \\
        SEAT_POLL_SECONDS=240 python scripts/wait_seat_publication.py

环境变量：REPORT_DATE / SEAT_DEADLINE(HH:MM) / SEAT_GRACE_MINUTES /
          SEAT_POLL_SECONDS / SEAT_TARGET / SEAT_GRACE_MAX_UNITS / SEAT_MAX_LEAD_HOURS
退出码：0=已发布齐，1=到点仍未齐，2=参数或输入错误
"""
from __future__ import annotations

import csv
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ts_config  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
PY = sys.executable
BEIJING = ZoneInfo("Asia/Shanghai")

DEFAULT_DEADLINE = "18:30"        # 用户 2026-10-13 定：原 17:00 偏早，交易所实测 18:19 才齐
DEFAULT_GRACE_MINUTES = 60
DEFAULT_POLL_SECONDS = 240
DEFAULT_GRACE_MAX_UNITS = 1
# 提前量上限（小时）：离开截止还那么久就不空等，直接按现状退出（2026-11-17 新增）。
DEFAULT_MAX_LEAD_HOURS = 6.0

# market 字段 → 发布单元。上期所与上期能源中心同批发布，合并为 SHFE。
UNIT_BY_MARKET = {
    "上期所": "SHFE",
    "上期能源": "SHFE",
    "郑商所": "CZCE",
    "大商所": "DCE",
    "广期所": "GFEX",
}
UNIT_LABEL = {"SHFE": "上期所+能源", "CZCE": "郑商所", "DCE": "大商所", "GFEX": "广期所"}


def publication_unit(market: str) -> str:
    """market 列 → 发布单元；未知市场按原名兜底，不静默并入某一所。"""
    return UNIT_BY_MARKET.get(str(market).strip(), f"未知({market})")


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def covered_symbols(report_date: str) -> set[str]:
    rows = read_csv_rows(DATA_DIR / f"fiona_main_position_rows_{report_date}.csv")
    return {r["symbol"].strip().upper() for r in rows if r.get("symbol", "").strip()}


def exchange_map(report_date: str) -> dict[str, str]:
    rows = read_csv_rows(DATA_DIR / f"fiona_main_quotes_{report_date}.csv")
    return {
        r["symbol"].strip().upper(): publication_unit(r.get("market", ""))
        for r in rows
        if r.get("symbol", "").strip()
    }


def expected_symbols(report_date: str) -> set[str]:
    """应有席位的品种集：以当日行情宇宙为准，剔除无席位页与链路排除的品种（SC/EC、SO 等）。"""
    excluded = set(ts_config.quote_only_varieties()) | set(
        ts_config.excluded_symbols("fiona_seat_rankings")
    )
    rows = read_csv_rows(DATA_DIR / f"fiona_main_quotes_{report_date}.csv")
    symbols = {r["symbol"].strip().upper() for r in rows if r.get("symbol", "").strip()}
    return symbols - excluded


def missing_units(expected: set[str], covered: set[str], exch: dict[str, str]) -> dict[str, list[str]]:
    """缺失品种按发布单元归组。"""
    grouped: dict[str, list[str]] = {}
    for symbol in sorted(expected - covered):
        grouped.setdefault(exch.get(symbol, "未知(无行情行)"), []).append(symbol)
    return grouped


def parse_hhmm(value: str) -> tuple[int, int]:
    hh, _, mm = value.strip().partition(":")
    if not hh.isdigit() or not mm.isdigit():
        raise ValueError(f"时间格式应为 HH:MM，收到 {value!r}")
    hour, minute = int(hh), int(mm)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"时间超出范围: {value!r}")
    return hour, minute


def at_or_before(now: datetime, deadline: tuple[int, int]) -> bool:
    return (now.hour, now.minute) >= deadline


def wait_block_reason(
    now: datetime,
    report_date: str,
    deadline: tuple[int, int],
    max_lead_hours: float,
) -> str | None:
    """不该空等的情形；返回 None 表示允许进入轮询。

    2026-11-17 事故：00:21 触发、REPORT_DATE 却是前一交易日，脚本按「现在早于 18:30」
    直接进入轮询，一路睡到当晚——而那一交易日的席位早已定型，等再久也不会变。
    同理，离截止还有十几个小时时也不该空等（日盘都没开，源侧不可能发布）。
    """
    today = now.strftime("%Y%m%d")
    if report_date < today:
        return f"报告日 {report_date} 已过（今日 {today}），席位已定型，不再等待"
    deadline_dt = now.replace(hour=deadline[0], minute=deadline[1], second=0, microsecond=0)
    lead_hours = (deadline_dt - now).total_seconds() / 3600
    if lead_hours > max_lead_hours:
        return (
            f"距截止 {deadline[0]:02d}:{deadline[1]:02d} 还有 {lead_hours:.1f} 小时"
            f"（上限 {max_lead_hours:g}），不空等"
        )
    return None


def is_complete(
    units: dict[str, list[str]],
    has_exchange_map: bool,
    covered: int,
    target: int | None,
) -> bool:
    """齐备判定。有交易所映射时，units 为空即代表无缺失。

    空 dict 是「齐了」，不是「判不了」——两者曾被混为一谈，导致覆盖已满却
    继续轮询到宽限耗尽（2026-10-13 冒烟测试发现）。判定依据必须按
    「有没有交易所映射」二选一，不能用 units 的真值来隐式选择。
    """
    if has_exchange_map:
        return not units
    return target is not None and covered >= target


def grace_until(now: datetime, deadline: tuple[int, int], grace_minutes: int) -> datetime:
    """宽限终点 = 当日截止时刻 + grace_minutes。"""
    base = now.replace(hour=deadline[0], minute=deadline[1], second=0, microsecond=0)
    return base + timedelta(minutes=grace_minutes)


def should_extend(
    now: datetime,
    deadline: tuple[int, int],
    grace_minutes: int,
    units: dict[str, list[str]],
    grace_max_units: int,
) -> bool:
    """已过截止时刻，且只差 <= grace_max_units 个发布单元时宽限。

    什么都不缺时**不宽限**——覆盖已齐却走到这里，说明是成功判定本身出了问题
    （如目标文件缺失），此时继续等只会白耗一个宽限窗口。
    """
    if not units:
        return False
    if not at_or_before(now, deadline):
        return False
    if len(units) > grace_max_units:
        return False
    return now < grace_until(now, deadline, grace_minutes)


def run_fetch(report_date: str) -> str:
    result = subprocess.run(
        [PY, str(ROOT / "scripts" / "fetch_fiona_seat_rankings.py")],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "REPORT_DATE": report_date, "PYTHONIOENCODING": "utf-8"},
    )
    return (result.stdout or "") + (result.stderr or "")


def main() -> None:
    report_date = os.environ.get("REPORT_DATE", "").strip() or datetime.now(BEIJING).strftime("%Y%m%d")
    if len(report_date) != 8 or not report_date.isdigit():
        print(f"[error] REPORT_DATE 需为 YYYYMMDD，收到 {report_date!r}")
        sys.exit(2)

    try:
        deadline = parse_hhmm(os.environ.get("SEAT_DEADLINE", DEFAULT_DEADLINE))
    except ValueError as exc:
        print(f"[error] {exc}")
        sys.exit(2)
    grace_minutes = int(os.environ.get("SEAT_GRACE_MINUTES", DEFAULT_GRACE_MINUTES))
    poll_seconds = int(os.environ.get("SEAT_POLL_SECONDS", DEFAULT_POLL_SECONDS))
    grace_max_units = int(os.environ.get("SEAT_GRACE_MAX_UNITS", DEFAULT_GRACE_MAX_UNITS))
    target = int(os.environ.get("SEAT_TARGET", "0")) or None
    max_lead_hours = float(os.environ.get("SEAT_MAX_LEAD_HOURS", DEFAULT_MAX_LEAD_HOURS))

    now0 = datetime.now(BEIJING)
    if report_date > now0.strftime("%Y%m%d"):
        print(f"[error] REPORT_DATE {report_date} 晚于今日 {now0:%Y%m%d}，拒绝为未来日期等待")
        sys.exit(2)
    block_reason = wait_block_reason(now0, report_date, deadline, max_lead_hours)

    expected = expected_symbols(report_date)
    if not expected:
        print(f"[error] 缺 data/fiona_main_quotes_{report_date}.csv，无法确定应有品种集——"
              f"请先跑 make daily 的 quotes 步骤（或本脚本不带报价先跑 seats）")
        sys.exit(2)
    exch = exchange_map(report_date)

    print(f"[info] 报告日 {report_date}｜应有席位品种 {len(expected)}｜截止 {deadline[0]:02d}:{deadline[1]:02d}"
          f"｜宽限 {grace_minutes} 分钟（仅当差 ≤{grace_max_units} 个发布单元）", flush=True)
    if block_reason:
        print(f"[info] {block_reason}", flush=True)
    if not exch:
        print("[warn] 当日行情 CSV 无 market 列，宽限逻辑不可用，仅按覆盖数等待", flush=True)

    while True:
        out = run_fetch(report_date)
        covered = covered_symbols(report_date)
        units = missing_units(expected, covered, exch) if exch else {}
        now = datetime.now(BEIJING)

        detail = "；".join(
            f"{UNIT_LABEL.get(u, u)} 缺 {len(v)} 个({','.join(v[:6])}{'…' if len(v) > 6 else ''})"
            for u, v in sorted(units.items())
        ) or "无缺失"
        ok = is_complete(units, bool(exch), len(covered), target)
        print(f"[{now:%H:%M:%S}] 覆盖 {len(covered)}/{len(expected)}｜{detail}", flush=True)

        if ok and (DATA_DIR / f"fiona_main_position_rows_{report_date}.csv").is_file():
            print(f"[done] {report_date} 席位已发布齐：{len(covered)} 个品种", flush=True)
            print(out[-500:], flush=True)
            sys.exit(0)

        if block_reason:
            print(f"[stop] {block_reason}；当前覆盖 {len(covered)}/{len(expected)}，不进入轮询。", flush=True)
            print("[hint] 已按现状退出，不发布残缺数据；如需继续等，可在截止后重跑，"
                  "或放宽 SEAT_MAX_LEAD_HOURS 重新判定。", flush=True)
            sys.exit(1)

        if should_extend(now, deadline, grace_minutes, units, grace_max_units):
            hard = grace_until(now, deadline, grace_minutes)
            print(f"[grace] 已过截止但只差 {len(units)} 个发布单元"
                  f"（{'、'.join(UNIT_LABEL.get(u, u) for u in sorted(units))}）"
                  f"→ 宽限至 {hard:%H:%M}", flush=True)
        elif at_or_before(now, deadline):
            if units and len(units) > grace_max_units:
                print(f"[stop] 已过截止且缺 {len(units)} 个发布单元"
                      f"（{'、'.join(UNIT_LABEL.get(u, u) for u in sorted(units))}），不宽限。", flush=True)
            else:
                print("[stop] 已过截止。", flush=True)
            print(f"[hint] 可重设 SEAT_DEADLINE / SEAT_GRACE_MINUTES 后再跑，"
                  f"或确认各交易所已发布后直接 make daily。", flush=True)
            sys.exit(1)

        time.sleep(poll_seconds)


if __name__ == "__main__":
    main()