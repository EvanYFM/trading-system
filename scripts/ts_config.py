"""ts_config —— 席位与品种口径的唯一加载器。

所有席位名单、品种排除名单、板块口径统一从 config/seat_universe.yaml 读取。
任何脚本不得再硬编码这些名单；修改口径先改 yaml。

用法（scripts 目录内的脚本，运行方式为 `python scripts/xxx.py`）：

    import ts_config

    DOMESTIC_BROKERS = ts_config.domestic_brokers()
    EXCLUDED_SYMBOLS = ts_config.excluded_symbols("fiona_seat_rankings")

同步守门：tests/test_spec_sync.py 校验 yaml 与 README「当前席位分组」一致。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "seat_universe.yaml"

# 允许的排除链路（与 yaml exclusion_pipelines 键一一对应）
PIPELINES = (
    "research_dashboard",
    "fiona_market_quotes",
    "fiona_seat_rankings",
    "tdx_market_quotes",
)


@lru_cache(maxsize=1)
def _load() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict) or "groups" not in data or "symbols" not in data:
        raise RuntimeError(f"{CONFIG_PATH} 结构不完整：缺少 groups/symbols 顶层键")
    return data


# ── 全量席位分组 ──────────────────────────────────────────────

def domestic_brokers() -> list[str]:
    return list(_load()["groups"]["domestic"])


def foreign_brokers() -> list[str]:
    return list(_load()["groups"]["foreign"])


def family_brokers() -> list[str]:
    return list(_load()["groups"]["family"])


def family_display_marks() -> dict[str, str]:
    return dict(_load()["groups"].get("family_display_marks", {}))


def seat_groups() -> dict[str, list[str]]:
    """返回 {"内资": [...], "外资": [...], "家人": [...]}，顺序即展示顺序。"""
    g = _load()["groups"]
    return {"内资": list(g["domestic"]), "外资": list(g["foreign"]), "家人": list(g["family"])}


# ── 席位流观察子集 ────────────────────────────────────────────

def seat_flow_foreign() -> list[str]:
    return list(_load()["seat_flow"]["foreign"])


def seat_flow_domestic() -> list[str]:
    return list(_load()["seat_flow"]["domestic"])


def seat_flow_brokers() -> list[str]:
    return seat_flow_foreign() + seat_flow_domestic()


# ── 品种口径 ──────────────────────────────────────────────────

def excluded_symbols(pipeline: str) -> frozenset[str]:
    if pipeline not in PIPELINES:
        raise ValueError(f"未知排除链路 {pipeline!r}；可用：{', '.join(PIPELINES)}")
    return frozenset(_load()["symbols"]["exclusion_pipelines"][pipeline])


def finance_symbols() -> frozenset[str]:
    return frozenset(_load()["symbols"]["finance"])


def dead_symbols() -> frozenset[str]:
    return frozenset(_load()["symbols"]["dead"])


def sector_overrides() -> dict[str, str]:
    return dict(_load()["symbols"]["sector_overrides"])


def analysis_sectors() -> frozenset[str]:
    return frozenset(_load()["symbols"]["analysis_sectors"])


def watchlist_symbols() -> frozenset[str]:
    return frozenset(_load()["symbols"]["watchlist"])


def quote_only_varieties() -> dict[str, str]:
    return dict(_load()["symbols"]["quote_only_varieties"])
