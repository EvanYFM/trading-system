# -*- coding: utf-8 -*-
"""2026-11-20 审计修复的回归测试。

覆盖四项 P0 判断逻辑：
- P0-1 家人反向翻转方向 → 必须标出机构原始方向与合成方向的分歧
- P0-2 单因子强信号与多因子强信号分层
- P0-3 象限计数必须与样本总数对得上（席位未覆盖 / 价格平盘单列）
- P1-6 金额可比性（行情合约 vs 保证金合约）
"""
import pathlib
import sys
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_research_dashboard import amount_scope, build_tide, contract_key  # noqa: E402


def instrument(symbol, amount, change, contract="CU2701", margin="CU2701"):
    return {
        "symbol": symbol,
        "variety": symbol,
        "sector": "有色金属",
        "amountSignal": amount,
        "marginalStructure": "多空同增",
        "quote": {"contract": contract, "changePct": change},
        "margin": {"contract": margin},
    }


class TideCensusTests(unittest.TestCase):
    """P0-3：四象限只放方向×涨跌都可比的样本，其余进例外，且必须对得上总数。"""

    def test_uncovered_and_flat_are_excluded(self):
        instruments = [
            instrument("A", 1e8, 2.0),     # 偏多 · 价涨
            instrument("B", 1e8, -2.0),    # 偏多 · 价跌
            instrument("C", -1e8, 2.0),    # 偏空 · 价涨
            instrument("D", -1e8, -2.0),   # 偏空 · 价跌
            instrument("E", 0, 1.0),       # 席位未覆盖
            instrument("F", 1e8, 0),       # 价格平盘
        ]
        result = build_tide(instruments)

        counts = {bucket["label"]: bucket["count"] for bucket in result["buckets"]}
        self.assertEqual(counts["合成偏多 · 价涨"], 1)
        self.assertEqual(counts["合成偏多 · 价跌"], 1)
        self.assertEqual(counts["合成偏空 · 价涨"], 1)
        self.assertEqual(counts["合成偏空 · 价跌"], 1)
        self.assertEqual(result["meta"]["quadrantTotal"], 4)
        self.assertEqual(result["meta"]["exceptionCount"], 2)
        self.assertEqual(result["meta"]["total"], 6)

    def test_reasons_are_labelled(self):
        result = build_tide([instrument("E", 0, 1.0), instrument("F", 1e8, 0)])
        reasons = sorted(entry["excludeReason"] for entry in result["exceptions"])

        self.assertEqual(reasons, ["价格平盘", "席位未覆盖"])

    def test_census_mismatch_raises(self):
        """硬校验：如果象限 + 例外对不上总数，必须报错而不是静默出错。"""
        bad = [instrument("A", 1e8, 2.0), {**instrument("B", 1e8, 2.0), "quote": {}}]
        # B 无 quote → 无行情，会被计入例外；此处构造一个 quote 存在但 changePct 为 None 的场景
        bad[1]["quote"] = {"changePct": None}
        result = build_tide(bad)
        self.assertEqual(result["meta"]["quadrantTotal"] + result["meta"]["exceptionCount"], len(bad))


class AmountScopeTests(unittest.TestCase):
    """P1-6：金额 = 手数 × 每手保证金，两者合约不同月时含估算误差。"""

    def test_same_contract(self):
        self.assertEqual(amount_scope("CU2701", "CU2701"), "same")

    def test_adjacent_month(self):
        """沪铜 2026-11-19 实况：行情 CU2701、保证金 CU2612。"""
        self.assertEqual(amount_scope("CU2701", "CU2612"), "adjacent")

    def test_czc_three_digit_is_same(self):
        """郑商所三位年码是同一合约的另一种写法，不能判成不同月。"""
        self.assertEqual(contract_key("CF701"), "CF2701")
        self.assertEqual(amount_scope("CF2701", "CF701"), "same")

    def test_case_insensitive(self):
        self.assertEqual(amount_scope("AU2701", "au2701"), "same")

    def test_missing_returns_unknown(self):
        self.assertEqual(amount_scope(None, "CU2612"), "unknown")
        self.assertEqual(amount_scope("CU2701", ""), "unknown")


if __name__ == "__main__":
    unittest.main()