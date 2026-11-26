"""端到端暴力交叉验证。

对小规模合成实例，独立枚举：
- 所有事务线性扩展（满足因果边的全序），
- 所有故障域排除子集（预算内），
- 短偏移区间内的每个整数世代偏移，
并直接在离散时间上检查每个读窗口是否存在单一瞬间返回整组页。
将暴力结论与 CDCL(T) 引擎的最少排除数、页分类、极小核逐项核对。
"""

import itertools
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from evidencefork.model import ModelEngine
from evidencefork.solver import solve


def tiny_problem():
    return {
        "initial_image": {
            "pages": [
                {"page": "P1", "value": "00", "sequence": 0},
                {"page": "P2", "value": "0f", "sequence": 0},
            ]
        },
        "write_log": [
            {"id": "T1", "commit_interval": [2, 6], "after": [],
             "writes": [{"page": "P1", "value": "aa"}]},
            {"id": "T2", "commit_interval": [4, 9], "after": ["T1"],
             "writes": [{"page": "P1", "value": "bb"},
                        {"page": "P2", "value": "cc"}]},
        ],
        "generations": [
            {"id": "G1", "offset_interval": [0, 2]},
        ],
        "fault_domains": ["D1", "D2"],
        "checkpoints": [5, 8],
        "exclusion_budget": 1,
        "observations": [
            # 窗口 [3,4] 本地，偏移 0..2 => 全局 [3,6]；
            # 切点只可见 T1 时 P1=aa
            {"id": "O1", "source": "S1", "fault_domain": "D1",
             "generation": "G1", "window": [3, 4],
             "reads": [{"page": "P1", "value": "aa", "sequence": 1}]},
            # 与 O1 同世代，偏移必须一致；窗口 [7,8] 可见全部事务
            {"id": "O2", "source": "S2", "fault_domain": "D2",
             "generation": "G1", "window": [7, 8],
             "reads": [{"page": "P1", "value": "bb", "sequence": 2},
                       {"page": "P2", "value": "cc", "sequence": 1}]},
        ],
    }


def linear_extensions(n, edges):
    """枚举满足因果边的所有全序（用事务下标表示）。"""
    result = []
    def rec(perm, used):
        if len(perm) == n:
            result.append(tuple(perm))
            return
        for i in range(n):
            if i in used:
                continue
            if all((a in used) for (a, b) in edges if b == i):
                rec(perm + [i], used | {i})
    rec([], set())
    return result


class BruteForce:
    """独立参考实现：显式枚举，不使用 SAT/差约束。"""

    def __init__(self, problem):
        self.p = problem
        self.init = {x["page"]: bytes.fromhex(x["value"])
                     for x in problem["initial_image"]["pages"]}
        self.tx = problem["write_log"]
        self.n = len(self.tx)
        self.tx_idx = {t["id"]: i for i, t in enumerate(self.tx)}
        self.edges = [(self.tx_idx[a], self.tx_idx[b])
                      for t in self.tx for a in t.get("after", [])
                      for b in [t["id"]]]
        self.gens = {g["id"]: g for g in problem["generations"]}
        self.domains = problem["fault_domains"]
        self.obs = problem["observations"]

    def page_value(self, pid, committed):
        """给定已提交事务下标集合，返回页当前值。"""
        val = self.init[pid]
        write_pages = {i: {w["page"]: w["value"]
                           for w in self.tx[i]["writes"]}
                       for i in range(self.n)}
        for i in committed:
            if pid in write_pages[i]:
                val = bytes.fromhex(write_pages[i][pid])
        return val

    def feasible_with_exclusions(self, excluded_domains, offsets):
        """给定排除域集合与各世代偏移，是否存在一致的提交时刻与全序。"""
        active = [o for o in self.obs
                  if o["fault_domain"] not in excluded_domains]
        for order in linear_extensions(self.n, self.edges):
            # 枚举每个事务在自身区间内的提交时刻（按事务下标取值）
            ranges = [range(self.tx[i]["commit_interval"][0],
                            self.tx[i]["commit_interval"][1] + 1)
                      for i in range(self.n)]
            for raw in itertools.product(*ranges):
                tmap = {i: raw[i] for i in range(self.n)}
                # 提交时刻互异
                if len(set(tmap.values())) != self.n:
                    continue
                # 提交时刻的先后必须与该全序一致
                if any(tmap[order[k]] >= tmap[order[k + 1]]
                       for k in range(self.n - 1)):
                    continue
                if self._observations_ok(active, offsets, tmap):
                    return True
        return False

    def _observations_ok(self, active, offsets, tmap):
        for o in active:
            shift = offsets[o["generation"]]
            lo = o["window"][0] + shift
            hi = o["window"][1] + shift
            # 切点：全局瞬间 u 必须落在窗口内，且观测值等于该瞬间状态
            instants = range(lo, hi + 1)
            ok = False
            for u in instants:
                committed = tuple(sorted(
                    i for i in range(self.n) if tmap[i] <= u))
                if all(self.page_value(r["page"], committed)
                       == bytes.fromhex(r["value"])
                       for r in o["reads"]):
                    ok = True
                    break
            if not ok:
                return False
        return True

    def min_exclusions(self, budget):
        gen_ids = list(self.gens)
        off_ranges = [range(self.gens[g]["offset_interval"][0],
                            self.gens[g]["offset_interval"][1] + 1)
                      for g in gen_ids]
        for k in range(budget + 1):
            for combo in itertools.combinations(self.domains, k):
                excluded = set(combo)
                for offvals in itertools.product(*off_ranges):
                    offsets = dict(zip(gen_ids, offvals))
                    if self.feasible_with_exclusions(excluded, offsets):
                        return k
        return None

    def minimal_bad_core(self, budget):
        ids = [o["id"] for o in self.obs]
        # 从全部观测逐个尝试删除，求包含极小不可满足子集
        current = list(range(len(self.obs)))
        gen_ids = list(self.gens)
        off_ranges = [range(self.gens[g]["offset_interval"][0],
                            self.gens[g]["offset_interval"][1] + 1)
                      for g in gen_ids]

        def feasible(subset):
            sub_obs = [self.obs[i] for i in subset]
            for k in range(budget + 1):
                for combo in itertools.combinations(self.domains, k):
                    excluded = set(combo)
                    active = [o for o in sub_obs
                              if o["fault_domain"] not in excluded]
                    for offvals in itertools.product(*off_ranges):
                        offsets = dict(zip(gen_ids, offvals))
                        saved = self.obs
                        self.obs = sub_obs
                        try:
                            if self.feasible_with_exclusions(
                                    excluded, offsets):
                                return True
                        finally:
                            self.obs = saved
            return False

        for cand in list(current):
            trial = [i for i in current if i != cand]
            if not feasible(trial):
                current = trial
        return sorted(ids[i] for i in current)


class TestBruteForceCrossCheck(unittest.TestCase):
    def setUp(self):
        self.problem = tiny_problem()

    def _brute_classification(self, problem):
        """暴力枚举所有最少排除世界，记录每页是否“存在改变/存在不变”。"""
        bf = BruteForce(problem)
        k = bf.min_exclusions(problem["exclusion_budget"])
        gen_ids = list(bf.gens)
        off_ranges = [range(bf.gens[g]["offset_interval"][0],
                            bf.gens[g]["offset_interval"][1] + 1)
                      for g in gen_ids]
        ever_changed = {pid: False for pid in bf.init}
        ever_same = {pid: False for pid in bf.init}
        for combo in itertools.combinations(bf.domains, k):
            excluded = set(combo)
            active = [o for o in bf.obs
                      if o["fault_domain"] not in excluded]
            for offvals in itertools.product(*off_ranges):
                offsets = dict(zip(gen_ids, offvals))
                for order in linear_extensions(bf.n, bf.edges):
                    rng = [range(bf.tx[i]["commit_interval"][0],
                                 bf.tx[i]["commit_interval"][1] + 1)
                           for i in range(bf.n)]
                    for raw in itertools.product(*rng):
                        tmap = {i: raw[i] for i in range(bf.n)}
                        if len(set(tmap.values())) != bf.n:
                            continue
                        if any(tmap[order[x]] >= tmap[order[x + 1]]
                               for x in range(bf.n - 1)):
                            continue
                        if not bf._observations_ok(active, offsets, tmap):
                            continue
                        for pid in bf.init:
                            c0 = tuple(sorted(i for i in range(bf.n)
                                              if tmap[i] <= problem["checkpoints"][0]))
                            c1 = tuple(sorted(i for i in range(bf.n)
                                              if tmap[i] <= problem["checkpoints"][1]))
                            if bf.page_value(pid, c0) != bf.page_value(pid, c1):
                                ever_changed[pid] = True
                            else:
                                ever_same[pid] = True
        labels = {}
        for pid in bf.init:
            if ever_changed[pid] and ever_same[pid]:
                labels[pid] = "possible"
            elif ever_changed[pid]:
                labels[pid] = "must_change"
            else:
                labels[pid] = "must_not_change"
        return k, labels

    def test_min_exclusion_matches(self):
        bf = BruteForce(self.problem)
        bf_k = bf.min_exclusions(self.problem["exclusion_budget"])
        engine = ModelEngine(self.problem)
        found = engine.find_min_exclusion()
        eng_k = None if found is None else found[0]
        self.assertEqual(bf_k, eng_k)

    def test_full_solve_matches_brute_force(self):
        bf = BruteForce(self.problem)
        bf_k = bf.min_exclusions(self.problem["exclusion_budget"])
        result = solve(json.loads(json.dumps(self.problem)))
        self.assertEqual(result["status"], "feasible")
        self.assertEqual(result["minimum_excluded_domains"], bf_k)
        # 见证世界的偏移必须落在声明区间内
        for off in result["witness"]["generation_offsets"]:
            g = next(g for g in self.problem["generations"]
                     if g["id"] == off["generation"])
            self.assertGreaterEqual(off["offset"], g["offset_interval"][0])
            self.assertLessEqual(off["offset"], g["offset_interval"][1])

    def test_classification_matches_brute_force(self):
        result = solve(json.loads(json.dumps(self.problem)))
        _k, brute_labels = self._brute_classification(self.problem)
        eng = {c["page"]: c["verdict"] for c in result["page_classification"]}
        for pid, label in brute_labels.items():
            self.assertEqual(eng[pid], label, "page %s" % pid)

    def test_infeasible_core_matches(self):
        p = json.loads(json.dumps(self.problem))
        p["exclusion_budget"] = 0
        # 加入一个无法在零预算下解释的矛盾观测（独立故障域）
        p["observations"].append({
            "id": "O3", "source": "S3", "fault_domain": "D1",
            "generation": "G1", "window": [0, 1],
            "reads": [{"page": "P1", "value": "bb", "sequence": 2}]})
        bf = BruteForce(p)
        bf_core = bf.minimal_bad_core(0)
        result = solve(p)
        self.assertEqual(result["status"], "infeasible")
        self.assertEqual(
            set(result["minimal_unexplainable_observations"]),
            set(bf_core))
        # 极小核：删除核内任一观测后其余部分必须可解释
        core = result["minimal_unexplainable_observations"]
        for oid in core:
            sub = json.loads(json.dumps(p))
            sub["observations"] = [
                o for o in sub["observations"] if o["id"] != oid]
            r = solve(sub)
            self.assertEqual(r["status"], "feasible",
                             "核 %s 不满足包含极小性" % oid)


if __name__ == "__main__":
    unittest.main()
