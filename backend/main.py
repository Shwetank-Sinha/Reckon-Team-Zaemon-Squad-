"""FastAPI server and API endpoints for RECKON HR reimbursement RAG assistant."""

from __future__ import annotations

import contextlib
import hashlib
import logging
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

try:
    from backend.config import DB_PATH, POLICIES_PATH, STATIC_DIR
    from backend.engine import (
        answer_query,
        check_security_guardrail,
        init_engine_tables,
        invalidate_stale_cache,
        reset_employee_data,
        reset_session_or_all,
        run_dual_chat,
    )
    from backend.ingest import get_connection, ingest_policies, parse_policy_sections
except ImportError:
    from config import DB_PATH, POLICIES_PATH, STATIC_DIR
    from engine import (
        answer_query,
        check_security_guardrail,
        init_engine_tables,
        invalidate_stale_cache,
        reset_employee_data,
        reset_session_or_all,
        run_dual_chat,
    )
    from ingest import get_connection, ingest_policies, parse_policy_sections

from authority_dashboard import routes, store

logger = logging.getLogger("reckon")

STAGE_KEYS = (
    "stage_01_ingestion",
    "stage_02_embeddings",
    "stage_03_vectordb",
    "stage_04_retrieval",
    "stage_05_reranking",
    "stage_06_context",
    "stage_07_llm",
    "stage_08_infra",
)


def _ensure_kb_ready() -> None:
    """Ensure SQLite tables exist and sync policies.md via SHA-256 delta ingestion."""
    with contextlib.closing(get_connection(DB_PATH)) as conn, conn:
        init_engine_tables(conn)
    summary = ingest_policies(db_path=DB_PATH, client=app.state.provider)
    if summary.get("embedded", 0) > 0:
        logger.info("Synced policies into SQLite: %s", summary)


@asynccontextmanager
async def lifespan(_: FastAPI):
    store.initialize()
    with contextlib.closing(get_connection(DB_PATH)) as conn, conn:
        init_engine_tables(conn)
    yield


app = FastAPI(title="RECKON · Cost-Efficient HR Assistant", lifespan=lifespan)
app.state.provider = None
app.state.offline = False
app.include_router(routes.router)
app.mount("/authority-assets", StaticFiles(directory=str(routes.WEB / "assets")), name="authority-assets")


@app.middleware("http")
async def privacy_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    if request.url.path.startswith(("/authority", "/login")):
        response.headers["Content-Security-Policy"] = "default-src 'self'; object-src 'none'; base-uri 'none'"
    return response


class ChatRequest(BaseModel):
    session_id: str = Field(default="default", min_length=1)
    query: str = Field(min_length=1)
    mode: Literal["optimized", "baseline"] = "optimized"


class DualChatRequest(BaseModel):
    session_id: str = Field(default="default", min_length=1)
    query: str = Field(min_length=1)


class ResetRequest(BaseModel):
    session_id: str = Field(default="default", min_length=1)
    reset_all: bool = False
    clear_cache: bool = False


class EmployeeResetRequest(BaseModel):
    include_history: bool = False


class PolicyUploadRequest(BaseModel):
    content: str = Field(min_length=1)
    filename: str = Field(default="policies.md", min_length=1)


def _format_chat_response(result: dict[str, Any]) -> dict[str, Any]:
    costs = result["costs"]
    cost_breakdown = {k: v for k, v in costs.items() if k.startswith("stage_")}
    citations = [
        {
            "section_id": src["section_id"],
            "topic": src["topic"],
            "score": src["score"],
        }
        for src in result["sources"]
    ]
    return {
        "answer": result["answer"],
        "citations": citations,
        "state": result["session_state"],
        "model_used": result["model_used"],
        "routed_model": result.get("routed_model", result["model_used"]),
        "requested_model": result.get("requested_model"),
        "cache_hit": result["cache_hit"],
        "latency_ms": result["latency_ms"],
        "cost_breakdown_inr": cost_breakdown,
        "total_turn_cost_inr": costs["total_cost_inr"],
        "baseline_equivalent_cost_inr": costs["baseline_equivalent_cost_inr"],
        "savings_pct": costs["savings_pct"],
        "routing_reason": result["routing_reason"],
        "fallback_triggered": result["fallback_triggered"],
        "tokens": result["tokens"],
        "policy_grounded": len(citations) > 0,
        "verified_citations": len(citations),
        "mode": result["mode"],
        "session_id": result["session_id"],
    }


def _raise_http_for_engine_error(exc: Exception) -> None:
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, RuntimeError):
        msg = str(exc)
        status = 400 if "GEMINI_API_KEY" in msg else 500
        raise HTTPException(status_code=status, detail=msg) from exc
    msg = str(exc)
    lower = msg.lower()
    if (
        "api_key" in lower
        or "api key" in lower
        or "permission_denied" in lower
        or "unauthenticated" in lower
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid or unauthorized GEMINI_API_KEY: {msg}",
        ) from exc
    raise HTTPException(status_code=500, detail=f"Engine error: {msg}") from exc


@app.get("/static/index.html", include_in_schema=False)
@app.get("/")
def serve_index(request: Request) -> Response:
    """Serve the single-page RECKON UI."""
    if not routes.PUBLIC_ACCESS and not routes.account(request, "employee"):
        return RedirectResponse("/showcase")
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    """Prevent browser 404 console noise for favicon requests."""
    return Response(status_code=204)


def _thread(user, session_id):
    return user["owner"] + "." + hashlib.sha256(session_id.strip().encode()).hexdigest()


@contextlib.contextmanager
def _audited_turn(req, user, mode):
    query = req.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Query must not be empty.")
    thread = _thread(user, req.session_id)
    guard = check_security_guardrail(query)
    completed = []
    failed = True
    try:
        if not guard[0]:
            _ensure_kb_ready()
        yield thread, query, completed
        failed = False
    except Exception as exc:  # noqa: BLE001
        _raise_http_for_engine_error(exc)
        raise
    finally:
        store.record(user["name"], thread, query, mode, guard, completed, failed)


@app.post("/api/chat")
def chat(req: ChatRequest, user=Depends(routes.employee)) -> dict[str, Any]:
    with _audited_turn(req, user, req.mode) as (thread, query, completed):
        result = answer_query(query=query, session_id=thread, mode=req.mode, db_path=DB_PATH,
                              client=app.state.provider, cache_owner=user["owner"])
        completed.append(result)
        return _format_chat_response(result)


@app.post("/api/chat/dual")
async def chat_dual(req: DualChatRequest, user=Depends(routes.employee)) -> dict[str, Any]:
    """Run both Baseline and RECKON Optimized concurrently on the exact same query."""
    with _audited_turn(req, user, "dual") as (thread, query, completed):
        dual = await run_dual_chat(session_id=thread, query=query, db_path=DB_PATH,
                                   client=app.state.provider, cache_owner=user["owner"],
                                   completed=completed)

    return {
        "query": dual["query"],
        "session_id": dual["session_id"],
        "baseline": _format_chat_response(dual["baseline"]),
        "optimized": _format_chat_response(dual["optimized"]),
        "delta_inr": dual["delta_inr"],
        "delta_latency_ms": dual["delta_latency_ms"],
        "savings_pct": dual["savings_pct"],
    }


def _build_mode_ledger_summary(conn, mode: str, scope: str) -> dict[str, Any]:
    stage_sums = ", ".join(f"COALESCE(SUM({k}), 0.0) AS {k}" for k in STAGE_KEYS)
    row = conn.execute(
        f"""
        SELECT
            COUNT(*) AS turn_count,
            COALESCE(SUM(total_cost_inr), 0.0) AS total_cost_inr,
            COALESCE(AVG(total_cost_inr), 0.0) AS avg_cost_inr,
            COALESCE(AVG(latency_ms), 0.0) AS avg_latency_ms,
            COALESCE(SUM(cache_hit), 0) AS cache_hits,
            {stage_sums}
        FROM cost_ledger
        WHERE mode = ? AND session_id GLOB ?
        """,
        (mode, scope),
    ).fetchone()

    summary: dict[str, Any] = {
        "turn_count": int(row["turn_count"]),
        "total_cost_inr": round(float(row["total_cost_inr"]), 6),
        "avg_cost_inr": round(float(row["avg_cost_inr"]), 6),
        "avg_latency_ms": round(float(row["avg_latency_ms"]), 2),
        "stage_totals": {k: round(float(row[k]), 6) for k in STAGE_KEYS},
    }
    if mode == "optimized":
        summary["cache_hits"] = int(row["cache_hits"])
    return summary


@app.get("/api/ledger")
def get_ledger(limit: int = 20, user=Depends(routes.employee)) -> dict[str, Any]:
    """Return recent cost_ledger turns, aggregate summary, and split dual_summary ledgers."""
    scope = user["owner"] + ".*"
    with contextlib.closing(get_connection(DB_PATH)) as conn:
        init_engine_tables(conn)
        recent_rows = conn.execute(
            """
            SELECT id, session_id, mode, query_text, model_used, cache_hit,
                   prompt_tokens, completion_tokens, embed_tokens,
                   stage_01_ingestion, stage_02_embeddings, stage_03_vectordb,
                   stage_04_retrieval, stage_05_reranking, stage_06_context,
                   stage_07_llm, stage_08_infra, total_cost_inr,
                   baseline_equivalent_cost_inr, savings_pct, latency_ms, created_at
            FROM cost_ledger
            WHERE session_id GLOB ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (scope, max(1, min(limit, 200))),
        ).fetchall()

        agg = conn.execute(
            """
            SELECT
                COUNT(*) AS total_turns,
                COALESCE(SUM(CASE WHEN mode = 'optimized' THEN 1 ELSE 0 END), 0) AS optimized_turns,
                COALESCE(SUM(CASE WHEN mode = 'baseline' THEN 1 ELSE 0 END), 0) AS baseline_turns,
                COALESCE(AVG(CASE WHEN mode = 'optimized' THEN total_cost_inr END), 0.0) AS avg_optimized_cost_inr,
                COALESCE(AVG(CASE WHEN mode = 'baseline' THEN total_cost_inr END), 0.0) AS avg_baseline_cost_inr,
                COALESCE(SUM(baseline_equivalent_cost_inr - total_cost_inr), 0.0) AS total_saved_inr,
                COALESCE(SUM(baseline_equivalent_cost_inr), 0.0) AS sum_baseline_equiv_inr,
                COALESCE(SUM(CASE WHEN mode = 'optimized' AND cache_hit = 1 THEN 1 ELSE 0 END), 0) AS opt_cache_hits
            FROM cost_ledger
            WHERE session_id GLOB ?
            """, (scope,)
        ).fetchone()

        baseline_ledger = _build_mode_ledger_summary(conn, "baseline", scope)
        optimized_ledger = _build_mode_ledger_summary(conn, "optimized", scope)

    total_turns = int(agg["total_turns"])
    optimized_turns = int(agg["optimized_turns"])
    baseline_turns = int(agg["baseline_turns"])
    total_saved = float(agg["total_saved_inr"])
    sum_baseline_equiv = float(agg["sum_baseline_equiv_inr"])
    overall_savings_pct = (
        round((total_saved / sum_baseline_equiv) * 100.0, 2)
        if sum_baseline_equiv > 0
        else 0.0
    )
    cache_hit_rate_pct = (
        round((int(agg["opt_cache_hits"]) / optimized_turns) * 100.0, 2)
        if optimized_turns > 0
        else 0.0
    )

    dual_base_total = baseline_ledger["total_cost_inr"]
    dual_opt_total = optimized_ledger["total_cost_inr"]
    if dual_base_total > 0 and dual_opt_total > 0:
        dual_net_saved = round(dual_base_total - dual_opt_total, 6)
        dual_savings_pct = round((dual_net_saved / dual_base_total) * 100.0, 2)
    else:
        dual_net_saved = round(total_saved, 6)
        dual_savings_pct = overall_savings_pct

    return {
        "recent_turns": [dict(r) for r in recent_rows],
        "summary": {
            "total_turns": total_turns,
            "optimized_turns": optimized_turns,
            "baseline_turns": baseline_turns,
            "avg_optimized_cost_inr": round(float(agg["avg_optimized_cost_inr"]), 6),
            "avg_baseline_cost_inr": round(float(agg["avg_baseline_cost_inr"]), 6),
            "total_saved_inr": round(total_saved, 6),
            "overall_savings_pct": overall_savings_pct,
            "cache_hit_rate_pct": cache_hit_rate_pct,
        },
        "dual_summary": {
            "baseline_ledger": baseline_ledger,
            "optimized_ledger": optimized_ledger,
            "net_saved_inr": dual_net_saved,
            "overall_savings_pct": dual_savings_pct,
        },
    }


@app.post("/api/reset/mine")
def reset_mine(req: EmployeeResetRequest, user=Depends(routes.employee)) -> dict[str, int]:
    removed = reset_employee_data(user["owner"], include_history=req.include_history, db_path=DB_PATH)
    return {"cleared_entries": removed}


@app.post("/api/reset")
def reset_session(req: ResetRequest, request: Request) -> dict[str, Any]:
    """Reset active session namespaces or wipe all telemetry/cache tables while keeping KB chunks."""
    if req.reset_all or req.clear_cache:
        routes.admin(request)
        if app.state.offline:
            raise HTTPException(403, "Global reset disabled in offline mode.")
    user = routes.employee(request) if not req.reset_all else None
    return reset_session_or_all(
        session_id=_thread(user, req.session_id) if user else "all",
        db_path=DB_PATH,
        reset_all=req.reset_all,
        clear_cache=req.clear_cache,
    )


@app.post("/api/policies/upload")
def upload_policies(req: PolicyUploadRequest, user=Depends(routes.admin)) -> dict[str, Any]:
    """Upload updated markdown policies, delta-re-embed changed sections, and evict stale cache."""
    if app.state.offline:
        raise HTTPException(403, "Edit the local policy file in offline mode.")
    markdown_text = req.content.strip()
    if not markdown_text:
        raise HTTPException(status_code=400, detail="Policy markdown content must not be empty.")
    sections = parse_policy_sections(markdown_text)
    if not sections:
        raise HTTPException(
            status_code=400,
            detail="Policy markdown must contain at least one '## <Section Title>' heading.",
        )

    try:
        POLICIES_PATH.parent.mkdir(parents=True, exist_ok=True)
        POLICIES_PATH.write_text(markdown_text + "\n", encoding="utf-8")
        summary = ingest_policies(policies_path=POLICIES_PATH, db_path=DB_PATH)
        evicted = invalidate_stale_cache(db_path=DB_PATH)
    except Exception as exc:  # noqa: BLE001
        _raise_http_for_engine_error(exc)
        raise

    return {
        "status": "updated",
        "filename": req.filename,
        "ingestion": summary,
        "stale_cache_evicted": evicted,
    }
