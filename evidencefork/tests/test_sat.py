"""CDCL SAT 求解器单元测试：随机 CNF 与暴力枚举逐例核对，含假设语义。"""

import itertools
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from evidencefork.sat import SATSolver, lit, neg


def brute_satisfiable(clauses, n_vars):
    for combo in itertools.product([0, 1], repeat=n_vars):
        if all(
            any((combo[p >> 1] == 1) == ((p & 1) == 0) for p in c)
            for c in clauses
        ):
            return True
    return False


def random_cnf(rnd, n_vars, n_clauses):
    clauses = []
    for _ in range(n_clauses):
        k = rnd.randint(1, min(3, n_vars))
        vs = rnd.sample(range(n_vars), k)
        clauses.append([lit(v, rnd.random() < 0.5) for v in vs])
    return clauses


class TestSAT(unittest.TestCase):
    def test_random_cnf_against_brute_force(self):
        for seed in range(400):
            rnd = random.Random(seed)
            n_vars = rnd.randint(1, 7)
            n_clauses = rnd.randint(1, 18)
            clauses = random_cnf(rnd, n_vars, n_clauses)
            sat = SATSolver()
            for _ in range(n_vars):
                sat.new_var()
            for c in clauses:
                sat.add_clause(c)
            got = sat.solve()
            expect = brute_satisfiable(clauses, n_vars)
            self.assertEqual(got, expect, "seed=%d" % seed)
            if got:
                model = sat.model()
                for c in clauses:
                    self.assertTrue(
                        any((model[p >> 1] == 1) == ((p & 1) == 0)
                            for p in c))

    def test_assumptions_are_hard_constraints(self):
        # 子句 x0 ∨ x1：假设 ¬x0、¬x1 必须不可满足
        sat = SATSolver()
        vs = [sat.new_var() for _ in range(2)]
        sat.add_clause([lit(vs[0]), lit(vs[1])])
        self.assertFalse(
            sat.solve([neg(lit(vs[0])), neg(lit(vs[1]))]))
        # 不同假设组合仍可独立求解（查询间不泄漏）
        self.assertTrue(sat.solve([neg(lit(vs[0])), lit(vs[1])]))
        self.assertTrue(sat.solve([lit(vs[0])]))
        self.assertEqual(sat.model()[vs[0]], 1)

    def test_repeated_queries_independent(self):
        sat = SATSolver()
        vs = [sat.new_var() for _ in range(4)]
        for i in range(3):
            sat.add_clause([lit(vs[i]), lit(vs[i + 1])])
        # 先查不可满足组合，再查可满足组合，状态不应污染
        self.assertFalse(sat.solve([neg(lit(v)) for v in vs]))
        self.assertTrue(sat.solve([lit(vs[0])]))

    def test_tautology_and_empty(self):
        sat = SATSolver()
        v = sat.new_var()
        sat.add_clause([lit(v), neg(lit(v))])   # 重言式
        self.assertTrue(sat.solve())
        sat.add_clause([])                        # 空子句
        self.assertFalse(sat.solve())


if __name__ == "__main__":
    unittest.main()
