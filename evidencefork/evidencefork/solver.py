"""顶层求解编排：最少故障域排除、页三分类、见证与极小不可解释核。"""

from .model import ModelEngine, InputError, sha256_hex


def solve(problem: dict) -> dict:
    engine = ModelEngine(problem)
    found = engine.find_min_exclusion()
    if found is None:
        core_ids = engine.minimal_bad_observations()
        return {
            "status": "infeasible",
            "exclusion_budget": engine.budget,
            "minimum_excluded_domains": None,
            "minimal_unexplainable_observations": core_ids,
            "page_classification": {},
            "witness": None,
        }

    k, base_assumptions = found
    minimal_world, _fixed, domain_assumptions = engine.minimize_world(
        k, base_assumptions)
    classification, page_witnesses = engine.classify_pages(
        k, domain_assumptions)
    return {
        "status": "feasible",
        "exclusion_budget": engine.budget,
        "minimum_excluded_domains": k,
        "excluded_domains": minimal_world["excluded_domains"],
        "checkpoints": engine.cp,
        "page_classification": [
            {"page": pid, "verdict": classification[pid],
             "witness_world": page_witnesses[pid]}
            for pid in engine.page_ids
        ],
        "witness": minimal_world,
        "minimal_unexplainable_observations": [],
    }
