"""Offline hackathon evidence. Run from the repo with python temp/audit_replay.py.

This supplements the strict suite. Variants deliberately change routing, so we
score the same answer assertions independently of the unmodified route checks.
Only temporary databases, the bundled model double and synthetic inputs are used.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import config, engine, ingest
from tests.eval_models import PolicyAwareMockModels
from tests.eval_runner import POLICY, STAGES, check_answer
from tests.test_eval_suite import CASES, THREAD

MODES = ("baseline", "optimized")
VARIANTS = ("baseline_once", "strong_only", "no_cache", "unpruned", "no_section_boost", "no_local_calculator")


def local_price(result, searches):
    """Reprice captured counts with one local card. No paid third-party DB or reranker."""
    tokens = result["tokens"]
    prompt, output = tokens["prompt"], tokens["completion"]
    if result["model_used"] == config.LITE_MODEL:
        in_rate, out_rate = config.FAST_INPUT_PER_1M, config.FAST_OUTPUT_PER_1M
    else:
        in_rate, out_rate = config.REASONING_INPUT_PER_1M, config.REASONING_OUTPUT_PER_1M
    context = max(prompt, tokens["embed"]) or tokens["baseline_equiv_prompt"]
    return (
        config.OPTIMIZED_EMBED_PER_1M * (tokens["embed"] + config.KB_EST_TOKENS
                                        / config.KB_AMORTIZED_MONTHLY_QUERIES) / 1e6
        + config.STAGE_04_LOCAL_RETRIEVAL_PER_QUERY * searches
        + config.OPTIMIZED_CONTEXT_PER_1K_TOKENS * context / 1000
        + (prompt * in_rate + output * out_rate) / 1e6
        + config.INFRA_PER_TURN
    )


def replay(scenario):
    mode = "baseline" if scenario in ("baseline", "baseline_once") else "optimized"
    provider = SimpleNamespace(models=PolicyAwareMockModels())
    search = engine.hybrid_search
    classify = engine.classify_query_complexity
    baseline_prompt = engine._build_baseline_prompt
    markdown = POLICY.read_text(encoding="utf-8")
    rows = []
    searches = 0

    def counted(*args, **kwargs):
        nonlocal searches
        searches += 1
        if scenario == "no_section_boost":
            kwargs.pop("section_hints", None)
        return search(*args, **kwargs)

    def strong(query):
        _, k, reason = classify(query)
        return config.STRONG_MODEL, k, reason

    def question_once(query, history, chunks):
        if history and history[-1] == ("user", query):
            history = history[:-1]
        return baseline_prompt(query, history, chunks)

    with ExitStack() as stack:
        stack.enter_context(patch.object(engine, "hybrid_search", counted))
        if scenario == "baseline_once":
            stack.enter_context(patch.object(engine, "_build_baseline_prompt", question_once))
        elif scenario == "strong_only":
            stack.enter_context(patch.object(engine, "classify_query_complexity", strong))
        elif scenario == "no_cache":
            stack.enter_context(patch.object(engine, "_lookup_semantic_cache", lambda *args: (None, [])))
        elif scenario == "unpruned":
            stack.enter_context(patch.object(engine, "_prune_chunk_for_optimized", lambda text: text))
        elif scenario == "no_local_calculator":
            stack.enter_context(patch.object(engine, "_try_python_calculator", lambda *args: None))

        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for case in CASES:
            db = root / f"{case.id}.db"
            source = root / "policies.md"
            initial = markdown
            if any(turn.update_policy for turn in case.turns):
                initial = markdown.replace("base room tariff.", "base room **tariff**.", 1)
            source.write_text(initial, encoding="utf-8")
            ingest.ingest_policies(source, db, provider)
            for n, turn in enumerate(case.turns, 1):
                if turn.update_policy:
                    source.write_text(markdown, encoding="utf-8")
                    ingest.ingest_policies(source, db, provider)
                    engine.invalidate_stale_cache(db)
                session = f"{case.id}-{n}" if case.category == "boundary" else case.id
                searches = 0
                result = engine.answer_query(turn.query, session, mode, db, client=provider)
                rows.append(dict(case=case.id, turn=n, costs=result["costs"],
                                 ok=not check_answer(turn, result["answer"]),
                                 local=local_price(result, searches), searches=searches,
                                 model=result["model_used"], prompt=result["tokens"]["prompt"]))
    return rows


def summary(rows):
    return dict(turns=len(rows), answer_passes=sum(r["ok"] for r in rows),
                scenario_inr=round(math.fsum(r["costs"]["total_cost_inr"] for r in rows), 8),
                local_inr=round(math.fsum(r["local"] for r in rows), 8),
                prompt_tokens=sum(r["prompt"] for r in rows), searches=sum(r["searches"] for r in rows))


def report(variants):
    threads = [c.id for c in CASES if c.category == THREAD]
    output = {"policy": str(POLICY.relative_to(ROOT)), "pricing": "offline estimates in INR"}
    for name in MODES + (VARIANTS if variants else ()):
        rows = replay(name)
        stats = summary(rows)
        stats["routes"] = dict(Counter(r["model"] for r in rows))
        if name in (*MODES, "baseline_once"):
            stats["stages"] = {s: round(math.fsum(r["costs"][s] for r in rows), 8) for s in STAGES}
            stats["threads"] = {key: summary([r for r in rows if r["case"] == key]) for key in threads}
            stats["thread_total"] = summary([r for r in rows if r["case"] in threads])
            stats["threads_passing_all_turns"] = sum(t["answer_passes"] == t["turns"]
                                                     for t in stats["threads"].values())
        stats["answer_failures"] = [f"{r['case']}.{r['turn']}" for r in rows if not r["ok"]]
        output[name] = stats
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variants", action="store_true", help="Also change one component at a time")
    print(json.dumps(report(parser.parse_args().variants), indent=2))
