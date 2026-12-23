"""100-query concurrent scalability load test for RECKON (SQLite WAL + flat unit cost)."""

from __future__ import annotations

import concurrent.futures
import pathlib
import sys
import tempfile
import time
import types
from statistics import mean
from typing import Any

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from packages.reckon_core.config import POLICIES_PATH  # noqa: E402
from packages.reckon_core.engine import answer_query  # noqa: E402
from packages.reckon_core.ingest import ingest_policies  # noqa: E402
from tests.test_eval_suite import PolicyAwareMockModels  # noqa: E402

SAMPLE_QUERIES: tuple[str, ...] = (
    "Bengaluru hotel limit?",
    "Tier-2 hotel limit?",
    "Daily meals cap?",
    "Who approves ₹12,000?",
    "Who approves ₹25,000?",
    "What is the ergonomic home-desk setup cap?",
    "What is our monthly broadband reimbursement limit?",
    "What is the annual learning budget?",
    "What is the commute pass limit?",
    "Does the ₹2,000 wellness fitness allowance carry forward?",
)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


def run_load_test(num_queries: int = 100, workers: int = 10) -> dict[str, Any]:
    client = types.SimpleNamespace(models=PolicyAwareMockModels())
    with tempfile.TemporaryDirectory() as td:
        db_path = pathlib.Path(td) / "load_test.db"
        ingest_policies(POLICIES_PATH, db_path, client=client)

        t0 = time.perf_counter()
        results: list[dict[str, Any]] = []
        errors: list[str] = []

        def _worker(i: int) -> dict[str, Any]:
            q = SAMPLE_QUERIES[i % len(SAMPLE_QUERIES)]
            return answer_query(
                query=q,
                session_id=f"load_user_{i % workers}",
                mode="optimized",
                db_path=db_path,
                client=client,
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_worker, i) for i in range(num_queries)]
            for fut in concurrent.futures.as_completed(futs):
                try:
                    results.append(fut.result())
                except Exception as exc:  # noqa: BLE001
                    errors.append(str(exc))

        wall_ms = round((time.perf_counter() - t0) * 1000, 2)

    latencies = [float(r["latency_ms"]) for r in results]
    costs = [float(r["costs"]["total_cost_inr"]) for r in results]
    cache_hits = sum(1 for r in results if r["cache_hit"])

    summary = {
        "queries": num_queries,
        "workers": workers,
        "completed": len(results),
        "errors": len(errors),
        "wall_ms": wall_ms,
        "p50_ms": round(_percentile(latencies, 50), 2),
        "p95_ms": round(_percentile(latencies, 95), 2),
        "p99_ms": round(_percentile(latencies, 99), 2),
        "avg_cost_inr": round(mean(costs), 6) if costs else 0.0,
        "max_cost_inr": round(max(costs), 6) if costs else 0.0,
        "cache_hit_pct": round((cache_hits / len(results)) * 100.0, 2) if results else 0.0,
    }

    print("\n=== RECKON 100-Query Concurrent Scalability Load Test ===")
    for k, v in summary.items():
        print(f"{k:<18}: {v}")
    if errors:
        print("Errors:", errors[:5])
    return summary


if __name__ == "__main__":
    out = run_load_test(num_queries=100, workers=10)
    if out["errors"] > 0:
        sys.exit(1)
