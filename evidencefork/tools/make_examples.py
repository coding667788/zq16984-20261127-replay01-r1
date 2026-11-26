"""生成 evidencefork 合成取证样例（纯标准库）。

运行：
    python tools/make_examples.py
在 examples/ 下生成三个 JSON：
- feasible_case.json      预算内可解释，含页三分类
- exclusion_case.json     需排除一个故障域
- infeasible_case.json    预算不足，输出包含关系极小观测核
"""

import hashlib
import json
import os


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def page(pid, value, sequence=0):
    return {"page": pid, "value": value.hex(),
            "sequence": sequence, "digest": digest(value)}


def write(pid, value):
    return {"page": pid, "value": value.hex(), "digest": digest(value)}


def read(pid, value, sequence=0):
    return {"page": pid, "value": value.hex(),
            "sequence": sequence, "digest": digest(value)}


def base_problem():
    return {
        "initial_image": {
            "pages": [
                page("P1", b"\x00\x00", 0),
                page("P2", b"\x10\x10", 0),
                page("P3", b"\x20\x20", 0),
            ]
        },
        "write_log": [
            {"id": "T1", "commit_interval": [10, 20],
             "after": [], "writes": [write("P1", b"\xaa\xaa")]},
            {"id": "T2", "commit_interval": [15, 30],
             "after": ["T1"], "writes": [write("P2", b"\xbb\xbb")]},
            {"id": "T3", "commit_interval": [25, 40],
             "after": ["T2"],
             "writes": [write("P1", b"\xcc\xcc"), write("P3", b"\xdd\xdd")]},
        ],
        "generations": [
            {"id": "G1", "offset_interval": [0, 5]},
            {"id": "G2", "offset_interval": [-3, 3]},
        ],
        "fault_domains": ["D1", "D2", "D3"],
        "checkpoints": [22, 35],
    }


def feasible_case():
    p = base_problem()
    p["exclusion_budget"] = 1
    # 偏移取 0 时：T1 约在 10..20，T2 在 20..30，T3 在 30..40
    p["observations"] = [
        # 窗口 [5,15]+0：只有 T1 可能提交 -> P1=aa，P2 仍为初值
        {"id": "O1", "source": "S1", "fault_domain": "D1",
         "generation": "G1", "window": [5, 15],
         "reads": [read("P1", b"\xaa\xaa", 1), read("P2", b"\x10\x10", 0)]},
        # 窗口 [24,26]+0：T1、T2 已提交，T3 尚未提交
        {"id": "O2", "source": "S2", "fault_domain": "D1",
         "generation": "G1", "window": [24, 26],
         "reads": [read("P1", b"\xaa\xaa", 1),
                   read("P2", b"\xbb\xbb", 1)]},
        # 同世代偏移一致：G2 取 0，窗口 [38,42] 可见全部三事务
        {"id": "O3", "source": "S3", "fault_domain": "D2",
         "generation": "G2", "window": [38, 42],
         "reads": [read("P1", b"\xcc\xcc", 2),
                   read("P2", b"\xbb\xbb", 1),
                   read("P3", b"\xdd\xdd", 1)]},
    ]
    return p


def exclusion_case():
    p = feasible_case()
    p["exclusion_budget"] = 1
    # O4 与任何世界都矛盾：声称 P1 在 T1 之前就是 aa（初值为 00）
    p["observations"].append(
        {"id": "O4", "source": "S4", "fault_domain": "D3",
         "generation": "G2", "window": [1, 5],
         "reads": [read("P1", b"\xaa\xaa", 1)]})
    return p


def infeasible_case():
    p = feasible_case()
    p["exclusion_budget"] = 0
    # O4 在 D3、O5 在 D1，零预算无法同时消化两个独立矛盾域
    p["observations"].append(
        {"id": "O4", "source": "S4", "fault_domain": "D3",
         "generation": "G2", "window": [1, 5],
         "reads": [read("P1", b"\xaa\xaa", 1)]})
    p["observations"].append(
        {"id": "O5", "source": "S5", "fault_domain": "D1",
         "generation": "G1", "window": [1, 5],
         "reads": [read("P2", b"\xbb\xbb", 1)]})
    return p


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    out_dir = os.path.join(os.path.dirname(here), "examples")
    os.makedirs(out_dir, exist_ok=True)
    cases = {
        "feasible_case.json": feasible_case(),
        "exclusion_case.json": exclusion_case(),
        "infeasible_case.json": infeasible_case(),
    }
    for name, data in cases.items():
        with open(os.path.join(out_dir, name), "w",
                  encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        print("wrote", name)


if __name__ == "__main__":
    main()
