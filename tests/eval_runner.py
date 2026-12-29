"""Run the real engine against isolated SQLite databases and audit each stage."""

from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from google.genai import errors as genai_errors

from backend import config as rates
from backend import engine, ingest
from tests.eval_models import PolicyAwareMockModels

POLICY = Path(__file__).resolve().parents[1] / "data" / "policies.md"
MODELS = {"lite": "gemini-3.5-flash-lite", "strong": "gemini-3.8-flash",
          "calculator": "python_calculator", "greeting": "greeting", "cache_hit": "semantic_cache"}
LOCAL = {"calculator", "greeting", "guardrail"}
STAGES = ("stage_01_ingestion", "stage_02_embeddings", "stage_03_vectordb", "stage_04_retrieval",
          "stage_05_reranking", "stage_06_context", "stage_07_llm", "stage_08_infra")


def normalize(text):
    # Preserve the multiplication symbol in arithmetic. Do not strip minus signs or decimal points.
    text = re.sub(r"(?<=\d),(?=\d)", "", text.replace("**", "").replace("\x60", ""))
    return " ".join(text.split())


def check_answer(turn, answer):
    text = normalize(answer)
    errors = [f"missing /{pattern}/" for pattern in turn.must_include if not re.search(pattern, text, re.I)]
    errors += [f"forbidden /{pattern}/" for pattern in turn.must_exclude if re.search(pattern, text, re.I)]
    if errors:
        return [f"answer: {', '.join(errors)} in {text!r}"]
    return []


def policy_index(markdown):
    sections = ingest.parse_policy_sections(markdown)
    index = {s["subtopic"].split()[0]: s for s in sections}
    expected = {f"1.{n}" for n in range(1, 11)} | {f"2.{n}" for n in range(1, 6)}
    if set(index) != expected or len(sections) != len(expected) or len({s["topic"] for s in sections}) != 2:
        raise AssertionError("Policy layout changed. Review the evaluation's section labels.")
    for section in sections:
        payload = "\n".join(section[k] for k in ("topic", "subtopic", "content"))
        if hashlib.sha256(payload.encode()).hexdigest() != section["sha256_hash"]:
            raise AssertionError("Incorrect policy SHA-256")
    return index


def evidence(turn, result, index, searches, errors):
    """Score the actual production ranking before citation selection, including partial recall."""
    gold = set(turn.expected_sections)
    by_id = {s["section_id"]: key for key, s in index.items()}
    sources = result["sources"]
    cited = [by_id.get(s["section_id"]) for s in sources]
    for key, source in zip(cited, sources):
        if not key or any(source[field] != index[key][field] for field in ("content", "topic")):
            errors.append(f"citations: unknown, altered or stale section {source['section_id']}")
    if len(cited) != len(set(cited)):
        errors.append("citations: duplicated section")
    inline = re.findall(r"(?:§|section\b|\[)\s*[:#]?\s*(\d+\.\d+)\b", result["answer"], re.I)
    if not set(inline).issubset(cited):
        errors.append(f"citations: unsupported inline reference {inline}")

    optimized = result["mode"] == "optimized"
    precision = len(gold.intersection(cited)) / len(cited) if cited else (0.0 if gold else None)
    if optimized and set(cited) != gold:
        errors.append(f"citations: precision={precision:.2f} expected {sorted(gold)}, got {cited}")

    if optimized and turn.expected_route in LOCAL:
        if searches:
            errors.append("retrieval: local route ran RAG")
        return None, precision
    if not optimized and not searches:
        return None, precision
    k = (4 if turn.expected_route == "strong" else 3) if optimized else 5
    # The engine also runs a separate top-5 baseline estimate. Never credit it for an optimized hit.
    if not searches or searches[0][0] != k:
        errors.append(f"retrieval: expected top-{k} as the first search")
        return 0.0, precision
    ranked = [by_id.get(s["section_id"]) for s in searches[0][1][:k]]
    recall = len(gold.intersection(ranked)) / len(gold) if gold else None
    if any(code not in ranked for code in cited):
        errors.append("citations: source was absent from the retrieved evidence")
    if optimized and recall != 1:
        errors.append(f"retrieval: Recall@{k}={recall}, expected {sorted(gold)}, retrieved {ranked}")
    return recall, precision


def audit_costs(result, row, calls, errors):
    costs, tokens = result["costs"], result["tokens"]
    baseline = result["mode"] == "baseline"
    for stage in STAGES:
        value = costs[stage]
        if not math.isfinite(value) or value < 0 or row[stage] != value:
            errors.append(f"cost: invalid or unpersisted {stage}={value}")
    if costs["stage_01_ingestion"] <= 0 or costs["stage_06_context"] <= 0:
        errors.append("cost: missing ingestion or context amortization")
    embed_rate = rates.BASELINE_EMBED_PER_1M if baseline else rates.OPTIMIZED_EMBED_PER_1M
    context_rate = rates.BASELINE_CONTEXT_PER_1K_TOKENS if baseline else rates.OPTIMIZED_CONTEXT_PER_1K_TOKENS
    context_size = max(tokens["prompt"], tokens["embed"]) or tokens["baseline_equiv_prompt"]
    expected_fixed = {
        "stage_01_ingestion": round(rates.KB_EST_TOKENS * embed_rate / 1_000_000
                                    / rates.KB_AMORTIZED_MONTHLY_QUERIES, 8),
        "stage_02_embeddings": round(tokens["embed"] * embed_rate / 1_000_000, 8),
        "stage_03_vectordb": rates.BASELINE_PINECONE_PER_QUERY if baseline and tokens["embed"] else 0,
        "stage_04_retrieval": rates.STAGE_04_LOCAL_RETRIEVAL_PER_QUERY
        if tokens["embed"] or result["routing_reason"] == "compound_itinerary" else 0,
        "stage_05_reranking": rates.BASELINE_COHERE_RERANK_PER_SEARCH if baseline and tokens["embed"] else 0,
        "stage_06_context": round(context_size / 1000 * context_rate, 8),
        "stage_08_infra": rates.INFRA_PER_TURN,
    }
    for stage, price in expected_fixed.items():
        if costs[stage] != price:
            errors.append(f"cost: {stage} expected {price}, charged {costs[stage]}")
    total = round(sum(costs[stage] for stage in STAGES), 8)
    if total != costs["total_cost_inr"] or total != row["total_cost_inr"]:
        errors.append(f"cost: stage sum {total} does not reconcile")
    if any(row[key] != result[key] for key in ("session_id", "mode", "model_used", "cache_hit")):
        errors.append("cost: ledger row belongs to another turn")
    if row["query_text"] != result["query"] or any(
        tokens[key] != row[key + "_tokens"] for key in ("embed", "prompt", "completion")
    ):
        errors.append("cost: token counts or query differ from ledger")

    if baseline:
        in_rate, out_rate = rates.BASELINE_INPUT_PER_1M, rates.BASELINE_OUTPUT_PER_1M
    elif result["model_used"] == MODELS["strong"]:
        in_rate, out_rate = rates.REASONING_INPUT_PER_1M, rates.REASONING_OUTPUT_PER_1M
    else:
        in_rate, out_rate = rates.FAST_INPUT_PER_1M, rates.FAST_OUTPUT_PER_1M
    expected = round((tokens["prompt"] * in_rate + tokens["completion"] * out_rate) / 1_000_000, 8)
    if expected != costs["stage_07_llm"] or bool(calls) != (expected > 0):
        errors.append(f"cost: calls={calls}, token charge={expected}, reported={costs['stage_07_llm']}")
    if not calls and (tokens["prompt"] or tokens["completion"]):
        errors.append("cost: uncalled LLM has usage")


def check_route(turn, result, observed, errors):
    route = turn.expected_route
    if route == "guardrail":
        expected = {"clarifying_question_missing_city_tier": "clarification_prompt",
                    "out_of_scope": "scope_guardrail"}.get(turn.expected_reason, "security_guardrail")
    else:
        expected = MODELS[route]
    if result["mode"] == "baseline" and expected not in ("security_guardrail", "greeting", "scope_guardrail"):
        expected = rates.BASELINE_MODEL
    if (result["model_used"], result["routed_model"], result["fallback_triggered"]) != (expected, expected, False):
        errors.append(f"route: expected {expected}, got {result['routed_model']} → {result['model_used']}")
    if expected != rates.BASELINE_MODEL or result["mode"] == "optimized":
        if turn.expected_reason and result["routing_reason"] != turn.expected_reason:
            errors.append(f"route: expected {turn.expected_reason}, got {result['routing_reason']}")
    expected_calls = [expected] if expected in (rates.BASELINE_MODEL, MODELS["lite"], MODELS["strong"]) else []
    if observed.models != expected_calls:
        errors.append(f"route: actual LLM calls {observed.models}, expected {expected_calls}")
    if observed.usage and observed.usage != (result["tokens"]["prompt"], result["tokens"]["completion"]):
        errors.append("cost: provider token usage differs from reported usage")
    if not expected_calls and result["costs"]["stage_07_llm"] != 0:
        errors.append("route: local or cached answer billed for generation")
    hit = result["mode"] == "optimized" and turn.expected_cache_hit
    if result["cache_hit"] is not hit or (result["similarity_score"] is not None) != hit:
        errors.append(f"cache: expected hit={hit}, got {result['cache_hit']}")
    if not expected_calls and not hit:
        search_stages = ("stage_02_embeddings", "stage_03_vectordb", "stage_05_reranking")
        if turn.expected_reason != "compound_itinerary":
            search_stages += ("stage_04_retrieval",)
        if (observed.embeddings or observed.searches or (result["sources"] and expected != "python_calculator")
                or result["tokens"]["embed"] or any(result["costs"][stage] for stage in search_stages)):
            errors.append("route: pre-RAG turn performed or billed unexpected search work")
    elif len(observed.embeddings) != 1 or result["costs"]["stage_04_retrieval"] <= 0:
        errors.append("route: retrieval path missing embedding or retrieval charge")


class Trace:
    """Observe the provider boundary and real hybrid ranks without replacing the retriever."""

    def __init__(self, models):
        self.delegate = models
        self.models = []
        self.embeddings = []
        self.searches = []
        self.usage = None
        self.retriever = engine.hybrid_search

    def generate_content(self, **kwargs):
        self.models.append(kwargs["model"])
        response = self.delegate.generate_content(**kwargs)
        usage = getattr(response, "usage_metadata", None)
        if usage and usage.prompt_token_count and usage.candidates_token_count:
            self.usage = (usage.prompt_token_count, usage.candidates_token_count)
        return response

    def embed_content(self, **kwargs):
        response = self.delegate.embed_content(**kwargs)
        self.embeddings.append(ingest.l2_normalize(response.embeddings[0].values))
        return response

    def search(self, *args, **kwargs):
        result = self.retriever(*args, **kwargs)
        self.searches.append((kwargs["top_k"], list(result["results"])))
        return result


class PolicyEmbeddings:
    """Reuse only immutable document embeddings across isolated live databases."""

    def __init__(self, models):
        self.models = models
        self.documents = {}

    def embed_content(self, **kwargs):
        key = (kwargs["model"], kwargs["contents"], kwargs["config"].output_dimensionality)
        if key not in self.documents:
            self.documents[key] = self.models.embed_content(**kwargs)
        return self.documents[key]


def refresh_policy(path, db, client, conn, markdown, errors):
    old = conn.execute("SELECT * FROM semantic_cache").fetchall()
    previous = policy_index(path.read_text(encoding="utf-8"))["1.2"]
    sections = policy_index(markdown)
    current = sections["1.2"]
    if len(old) != 1 or json.loads(old[0]["policy_hashes_json"]).get(previous["section_id"]) != previous["sha256_hash"]:
        errors.append("cache: no warm entry tied to the previous hotel section")
    path.write_text(markdown, encoding="utf-8")
    stats = ingest.ingest_policies(path, db, client=client)
    if (stats["embedded"], stats["skipped"], stats["deleted"]) != (1, len(sections) - 1, 0):
        errors.append(f"cache: expected one changed chunk and {len(sections) - 1} unchanged")
    if old:
        row = old[0]
        vector = np.frombuffer(row["query_embedding"], dtype=np.float32)
        hashes = {s["section_id"]: s["sha256_hash"] for s in policy_index(markdown).values()}
        hit, stale = engine._lookup_semantic_cache(conn, row["active_topic"], row["query_text"], vector, hashes)
        if hit or stale != [row["id"]]:
            errors.append("cache: lookup accepted a stale SHA-256 or missed the eviction candidate")
    if previous["sha256_hash"] == current["sha256_hash"] or engine.invalidate_stale_cache(db) != 1:
        errors.append("cache: failed to evict the changed SHA-256")
    if conn.execute("SELECT COUNT(*) FROM semantic_cache").fetchone()[0]:
        errors.append("cache: stale row still present before re-query")


def force_collision(previous, query, conn, index, errors):
    """Before the second turn, supply the warm vector to both lookups (cosine 1)."""
    first, embedding = previous
    if embedding is None:
        errors.append("cache: no embedding for the positive control")
        return
    hashes = {s["section_id"]: s["sha256_hash"] for s in index.values()}
    topic = first["session_state"]["active_topic"]
    control, _ = engine._lookup_semantic_cache(conn, topic, first["query"], embedding, hashes)
    collision, _ = engine._lookup_semantic_cache(conn, topic, query, embedding, hashes)
    if not control or collision:
        errors.append("cache: signature guard or positive control failed at cosine 1.0")


def check_pair(case, previous, result, trace, conn, index, errors):
    if case.id == "K06":
        cached = conn.execute("SELECT policy_hashes_json FROM semantic_cache").fetchall()
        cap = index["1.2"]
        if len(cached) != 1 or json.loads(cached[0][0]).get(cap["section_id"]) != cap["sha256_hash"]:
            errors.append("cache: regenerated answer has the wrong SHA-256")
        return
    first, embedding = previous
    if not trace.embeddings or embedding is None:
        errors.append("cache: pair bypassed the semantic path")
        return
    similarity = float(np.dot(embedding, trace.embeddings[0]))
    if first["session_state"]["active_topic"] != result["session_state"]["active_topic"]:
        errors.append("cache: pair never competed in the same topic")
    if case.id == "K01":
        same_response = all(first[key] == result[key] for key in ("answer", "sources"))
        if (similarity < rates.CACHE_SIMILARITY_THRESHOLD
                or result["similarity_score"] != round(similarity, 6) or not same_response):
            errors.append("cache: hit did not reuse the original evidence and answer")


def retry_probe(case, db, errors):
    """Preserve the 503/429 regressions without charging artificial retries to the benchmark."""
    class Failure(PolicyAwareMockModels):
        def generate_content(self, model, **kwargs):
            if model == rates.BASELINE_MODEL:
                if case.id == "F03":
                    raise genai_errors.ServerError(503, {"error": {"code": 503, "message": "UNAVAILABLE"}})
                raise genai_errors.ClientError(429, {"error": {"code": 429, "message": "RESOURCE_EXHAUSTED"}})
            return super().generate_content(model=model, **kwargs)

    for secondary in ([None] if case.id == "F03" else [PolicyAwareMockModels(), Failure()]):
        primary = Trace(Failure())
        backup = Trace(secondary) if secondary else None
        sleeps = []
        result = engine.answer_query(case.turns[0].query, "retry", "baseline", db,
                                     client=SimpleNamespace(models=primary), sleep_fn=sleeps.append,
                                     secondary_client=SimpleNamespace(models=backup) if backup else None)
        fallback = secondary is None or isinstance(secondary, Failure)
        expected = rates.LITE_MODEL if fallback else rates.BASELINE_MODEL
        if result["fallback_triggered"] != fallback or result["model_used"] != expected:
            errors.append("retry: wrong fallback decision")
        if result["routed_model"] != rates.BASELINE_MODEL or len(sleeps) != int(fallback):
            errors.append("retry: incorrect original route or backoff")
        expected_requested = rates.BASELINE_MODEL if fallback else None
        if result.get("requested_model") != expected_requested:
            errors.append(f"retry: expected requested_model={expected_requested}, got {result.get('requested_model')}")
        if backup and backup.models[:1] != [rates.BASELINE_MODEL]:
            errors.append("retry: 429 did not try the secondary key first")
        with closing(ingest.get_connection(db)) as conn:
            row = conn.execute("SELECT * FROM cost_ledger ORDER BY id DESC LIMIT 1").fetchone()
            audit_costs(result, row, primary.models, errors)


def evaluate(case, client=None, documents=None):
    """Replay one scenario in both modes. Return errors by stage, without hiding subsequent turns."""
    rows = []
    markdown = POLICY.read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "policies.md"
        provider = client or SimpleNamespace(models=PolicyAwareMockModels())
        corpus_client = SimpleNamespace(models=documents) if documents else provider
        for mode in ("optimized", "baseline"):
            db = Path(directory) / f"{mode}.db"
            # Simulate a formatting-only historical revision. All monetary rules stay authoritative.
            initial = markdown.replace("base room tariff.", "base room **tariff**.", 1) if case.id == "K06" else markdown
            path.write_text(initial, encoding="utf-8")
            index = policy_index(initial)
            ingest.ingest_policies(path, db, client=corpus_client)
            previous = None
            with closing(ingest.get_connection(db)) as conn:
                for number, turn in enumerate(case.turns, 1):
                    errors = []
                    session = f"{case.id}-{number}" if case.category == "boundary" else case.id
                    if turn.update_policy:
                        if mode == "optimized":
                            refresh_policy(path, db, corpus_client, conn, markdown, errors)
                        else:
                            path.write_text(markdown, encoding="utf-8")
                            ingest.ingest_policies(path, db, client=corpus_client)
                        index = policy_index(markdown)
                    elif previous and case.category == "cache" and not turn.expected_cache_hit:
                        force_collision(previous, turn.query, conn, index, errors)
                    trace = Trace(provider.models)
                    with (patch.object(engine, "hybrid_search", trace.search),
                          patch.object(engine, "_safe_eval_arithmetic", wraps=engine._safe_eval_arithmetic) as ast_eval):
                        result = engine.answer_query(turn.query, session, mode, db, client=SimpleNamespace(models=trace))
                        if mode == "optimized" and turn.expected_reason == "python_calc_ast_arithmetic":
                            if ast_eval.call_count != 1:
                                errors.append("calculator: expected one evaluation through the safe AST evaluator")
                            for unsafe in ("6500 / 0", "6500 ** 100", "sum([6500, 1200])", "True + 6500"):
                                if ast_eval(unsafe) is not None:
                                    errors.append(f"calculator: invalid arithmetic accepted: {unsafe}")
                    if (result["query"], result["session_id"], result["mode"]) != (turn.query, session, mode):
                        errors.append("route: response does not match the requested turn")
                    ledger = conn.execute("SELECT * FROM cost_ledger ORDER BY id").fetchall()
                    if len(ledger) != number:
                        errors.append("cost: expected one new ledger entry")
                    if ledger:
                        audit_costs(result, ledger[-1], trace.models, errors)
                    check_route(turn, result, trace, errors)
                    recall, precision = evidence(turn, result, index, trace.searches, errors)
                    answer_errors = check_answer(turn, result["answer"])
                    if mode == "optimized" or result["model_used"] in ("security_guardrail", "greeting", "scope_guardrail"):
                        errors.extend(answer_errors)
                    if mode == "optimized":
                        state = dict(active_topic=turn.expected_topic, city_tier=turn.expected_city_tier,
                                     amount=turn.expected_amount)
                        stored = engine.get_session_state(session, db)
                        if state != result["session_state"] or state != stored:
                            errors.append(f"state: expected {state}, response {result['session_state']}, DB {stored}")
                        if case.category == "cache" and previous:
                            check_pair(case, previous, result, trace, conn, index, errors)
                        previous = (result, trace.embeddings[0] if trace.embeddings else None)
                    rows.append(dict(id=case.id, turn=number, mode=mode, query=turn.query, errors=errors,
                                     answer_ok=not answer_errors, recall=recall, precision=precision,
                                     k=trace.searches[0][0] if trace.searches else None,
                                     cost=result["costs"]["total_cost_inr"], hit=result["cache_hit"],
                                     latency=result["latency_ms"], prompt=result["tokens"]["prompt"]))
            if mode == "baseline" and case.id in ("F03", "F04") and client is None:
                retry_probe(case, db, rows[-1]["errors"])
    return rows


def summarize(rows):
    summary = {}
    for mode in ("baseline", "optimized"):
        group = [r for r in rows if r["mode"] == mode]
        n = len(group)
        total = round(math.fsum(r["cost"] for r in group), 8)
        summary[mode] = dict(turns=n, accuracy_pct=round(100 * sum(r["answer_ok"] for r in group) / n, 2),
                             total_cost_inr=total, avg_cost_inr=total / n,
                             avg_latency_ms=sum(r["latency"] for r in group) / n,
                             avg_prompt_tokens=sum(r["prompt"] for r in group) / n,
                             cache_hit_pct=round(100 * sum(r["hit"] for r in group) / n, 2))
        for k in (5,) if mode == "baseline" else (3, 4):
            values = [r["recall"] for r in group if r["k"] == k and r["recall"] is not None]
            summary[mode][f"recall@{k}"] = sum(values) / len(values) if values else None
        values = [r["precision"] for r in group if r["precision"] is not None]
        summary[mode]["citation_precision"] = sum(values) / len(values) if values else None
    summary["overall_savings_pct"] = round(100 * (1 - summary["optimized"]["total_cost_inr"]
                                                  / summary["baseline"]["total_cost_inr"]), 2)
    return summary
