"""输入校验、故障域门控与中毒观测（摘要不匹配）测试。"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from evidencefork.model import ModelEngine, InputError
from evidencefork.solver import solve


def base_problem():
    return {
        "initial_image": {
            "pages": [
                {"page": "P1", "value": "00", "sequence": 0},
            ]
        },
        "write_log": [
            {"id": "T1", "commit_interval": [1, 5], "after": [],
             "writes": [{"page": "P1", "value": "aa"}]},
        ],
        "generations": [{"id": "G1", "offset_interval": [0, 1]}],
        "fault_domains": ["D1", "D2"],
        "checkpoints": [2, 6],
        "exclusion_budget": 1,
        "observations": [
            {"id": "O1", "source": "S1", "fault_domain": "D1",
             "generation": "G1", "window": [2, 3],
             "reads": [{"page": "P1", "value": "aa", "sequence": 1}]},
        ],
    }


class TestValidation(unittest.TestCase):
    def test_bad_hex_raises(self):
        p = base_problem()
        p["initial_image"]["pages"][0]["value"] = "zzz"
        with self.assertRaises(InputError):
            ModelEngine(p)

    def test_unknown_page_raises(self):
        p = base_problem()
        p["write_log"][0]["writes"][0]["page"] = "NOPE"
        with self.assertRaises(InputError):
            ModelEngine(p)

    def test_causal_cycle_raises(self):
        p = base_problem()
        p["write_log"].append(
            {"id": "T2", "commit_interval": [6, 9], "after": ["T1"],
             "writes": []})
        p["write_log"][0]["after"] = ["T2"]
        with self.assertRaises(InputError):
            ModelEngine(p)

    def test_empty_interval_raises(self):
        p = base_problem()
        p["write_log"][0]["commit_interval"] = [8, 3]
        with self.assertRaises(InputError):
            ModelEngine(p)

    def test_initial_digest_mismatch_raises(self):
        p = base_problem()
        p["initial_image"]["pages"][0]["digest"] = "00" * 32
        with self.assertRaises(InputError):
            ModelEngine(p)


class TestPoisonedObservation(unittest.TestCase):
    def test_bad_digest_forces_domain_exclusion(self):
        p = base_problem()
        # 观测摘要错误 => 该观测中毒，其故障域必须被排除
        p["observations"][0]["reads"][0]["digest"] = "ff" * 32
        result = solve(json.loads(json.dumps(p)))
        self.assertEqual(result["status"], "feasible")
        self.assertEqual(result["minimum_excluded_domains"], 1)
        self.assertEqual(result["excluded_domains"], ["D1"])

    def test_poison_over_budget_is_infeasible(self):
        p = base_problem()
        p["exclusion_budget"] = 0
        p["observations"][0]["reads"][0]["digest"] = "ff" * 32
        result = solve(json.loads(json.dumps(p)))
        self.assertEqual(result["status"], "infeasible")
        self.assertIn("O1",
                      result["minimal_unexplainable_observations"])

    def test_shared_domain_excludes_whole_domain(self):
        # 同一故障域内两条观测，其中一条中毒 => 整个域一起排除
        p = base_problem()
        p["observations"].append({
            "id": "O2", "source": "S1b", "fault_domain": "D1",
            "generation": "G1", "window": [4, 5],
            "reads": [{"page": "P1", "value": "aa", "sequence": 1,
                       "digest": "ff" * 32}]})
        result = solve(json.loads(json.dumps(p)))
        self.assertEqual(result["minimum_excluded_domains"], 1)
        self.assertEqual(result["excluded_domains"], ["D1"])


if __name__ == "__main__":
    unittest.main()
