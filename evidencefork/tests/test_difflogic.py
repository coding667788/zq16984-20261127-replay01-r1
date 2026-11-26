"""整数差约束（SPFA 负环）单元测试。"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from evidencefork.difflogic import DiffLogic


class TestDiffLogic(unittest.TestCase):
    def test_feasible_bounds(self):
        dl = DiffLogic()
        dl.node("Z")
        dl.node("x")
        dl.add_core_edge("Z", "x", 10)   # x <= 10
        dl.add_core_edge("x", "Z", 0)    # x >= 0
        self.assertIsNone(dl.check([-1, -1]))
        vals = dl.solve_values()
        self.assertGreaterEqual(vals["x"] - vals["Z"], 0)
        self.assertLessEqual(vals["x"] - vals["Z"], 10)

    def test_permanent_negative_cycle(self):
        dl = DiffLogic()
        dl.node("Z")
        dl.node("x")
        dl.add_core_edge("Z", "x", 5)
        dl.add_core_edge("x", "Z", -10)   # x >= 10 与 x <= 5 矛盾
        self.assertEqual(dl.check([-1, -1]), [])

    def test_gated_edges(self):
        dl = DiffLogic()
        dl.node("Z")
        dl.node("x")
        # 变量 v0：正文字 0 门控 x<=5；正文字 2 门控 x>=10
        dl.add_edge("Z", "x", 5, 0)
        dl.add_edge("x", "Z", -10, 2)
        # 仅第一条激活 => 可行
        self.assertIsNone(dl.check([1, 0]))
        # 两条都激活 => 负环，nogood 含两个门控的否定
        self.assertEqual(set(dl.check([1, 1])), {1, 3})
        # 仅第二条 => 可行
        self.assertIsNone(dl.check([0, 1]))
        # 都未决 => 边都不激活，可行
        self.assertIsNone(dl.check([-1, -1]))

    def test_large_bounds_no_enumeration(self):
        # 区间端点很大，求解应只做常数次松弛而非遍历整数
        dl = DiffLogic()
        dl.node("Z")
        dl.node("g")
        dl.add_core_edge("Z", "g", 10 ** 9)
        dl.add_core_edge("g", "Z", -(10 ** 9))
        self.assertIsNone(dl.check([-1, -1]))


if __name__ == "__main__":
    unittest.main()
