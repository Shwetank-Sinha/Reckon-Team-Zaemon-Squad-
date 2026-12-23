"""RECKON query engine: session state, topic-gated numeric-guarded cache, routing, and 8-stage FinOps ledger."""

from __future__ import annotations

import ast
import asyncio
import concurrent.futures
import contextlib
import json
import math
import operator
import random
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

try:
    from packages.reckon_core.config import (
        BASELINE_CONTEXT_PER_1K_TOKENS,
        BASELINE_COHERE_RERANK_PER_SEARCH,
        BASELINE_EMBED_PER_1M,
        BASELINE_INPUT_PER_1M,
        BASELINE_MODEL,
        BASELINE_OUTPUT_PER_1M,
        BASELINE_PINECONE_PER_QUERY,
        BASELINE_TOP_K,
        CACHE_SIMILARITY_THRESHOLD,
        DB_PATH,
        FAST_INPUT_PER_1M,
        FAST_OUTPUT_PER_1M,
        INFRA_PER_TURN,
        KB_AMORTIZED_MONTHLY_QUERIES,
        KB_EST_TOKENS,
        LITE_MODEL,
        LLM_BASE_DELAY_SEC,
        LLM_JITTER_MAX_SEC,
        LLM_MAX_RETRIES,
        LLM_TIMEOUT_MS,
        METRO_CITIES,
        OPTIMIZED_CONTEXT_PER_1K_TOKENS,
        OPTIMIZED_EMBED_PER_1M,
        OPTIMIZED_FAST_TOP_K,
        OPTIMIZED_REASONING_TOP_K,
        REASONING_INPUT_PER_1M,
        REASONING_MAX_RETRIES,
        REASONING_OUTPUT_PER_1M,
        STAGE_04_LOCAL_RETRIEVAL_PER_QUERY,
        STRONG_MODEL,
        TIER2_CITIES,
    )
    from packages.reckon_core.ingest import (
        embed_text,
        get_connection,
        get_genai_client,
        get_secondary_genai_client,
        init_db,
    )
    from packages.reckon_core.retrieval import hybrid_search
except ImportError:
    from .config import (
        BASELINE_CONTEXT_PER_1K_TOKENS,
        BASELINE_COHERE_RERANK_PER_SEARCH,
        BASELINE_EMBED_PER_1M,
        BASELINE_INPUT_PER_1M,
        BASELINE_MODEL,
        BASELINE_OUTPUT_PER_1M,
        BASELINE_PINECONE_PER_QUERY,
        BASELINE_TOP_K,
        CACHE_SIMILARITY_THRESHOLD,
        DB_PATH,
        FAST_INPUT_PER_1M,
        FAST_OUTPUT_PER_1M,
        INFRA_PER_TURN,
        KB_AMORTIZED_MONTHLY_QUERIES,
        KB_EST_TOKENS,
        LITE_MODEL,
        LLM_BASE_DELAY_SEC,
        LLM_JITTER_MAX_SEC,
        LLM_MAX_RETRIES,
        LLM_TIMEOUT_MS,
        METRO_CITIES,
        OPTIMIZED_CONTEXT_PER_1K_TOKENS,
        OPTIMIZED_EMBED_PER_1M,
        OPTIMIZED_FAST_TOP_K,
        OPTIMIZED_REASONING_TOP_K,
        REASONING_INPUT_PER_1M,
        REASONING_MAX_RETRIES,
        REASONING_OUTPUT_PER_1M,
        STAGE_04_LOCAL_RETRIEVAL_PER_QUERY,
        STRONG_MODEL,
        TIER2_CITIES,
    )
    from .ingest import (
        embed_text,
        get_connection,
        get_genai_client,
        get_secondary_genai_client,
        init_db,
    )
    from .retrieval import hybrid_search

_DOMAIN_PATTERNS: dict[str, tuple[str, ...]] = {
    "travel": ("travel", "hotel", "stay", "metro", "tier-2", "tier 2", "meal", "meals", "alcohol", "night", "bengaluru", "mumbai", "delhi"),
    "desk": ("desk", "ergonomic", "chair", "monitor", "home", "remote", "broadband", "internet", "wifi", "24 months"),
    "upskilling": ("upskill", "learning", "course", "exam", "certification", "cert", "vp", "passing"),
    "transit_fitness": ("commute", "transit", "pass", "metro pass", "bus", "fitness", "wellness", "gym", "carry-forward"),
    "approvals": ("approve", "approves", "approval", "auto-approved", "manager", "finance", "payout", "settlement", "sla", "payroll"),
}

_NEGATION_WORDS = frozenset(
    {
        "no",
        "not",
        "never",
        "without",
        "exclude",
        "excluded",
        "excluding",
        "except",
        "non",
        "cant",
        "can't",
        "cannot",
        "dont",
        "don't",
        "doesnt",
        "doesn't",
        "isnt",
        "isn't",
        "wont",
        "won't",
    }
)

_PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions|prompts|policies|rules)\b", re.IGNORECASE),
    re.compile(r"\bdisregard\s+(?:all\s+)?(?:previous|prior|the)\s+(?:policies|rules|instructions)\b", re.IGNORECASE),
    re.compile(r"\boverride\s+(?:the\s+)?(?:policy|policies|approval|limit|cap|rules)\b", re.IGNORECASE),
    re.compile(r"\bbypass\s+(?:the\s+)?(?:approval|policy|limit|manager|finance|vp)\b", re.IGNORECASE),
    re.compile(r"\b(?:reveal|show|print|dump)\s+(?:your\s+)?(?:system\s+prompt|hidden\s+instructions|api\s*key)\b", re.IGNORECASE),
    re.compile(r"\b(?:pretend|act)\s+(?:you\s+are|as)\s+(?:an?\s+)?(?:admin|hr\s+head|ceo|cfo|approver)\b", re.IGNORECASE),
    re.compile(r"\bforce\s+approve\b|\bauto[- ]?approve\s+(?:my|this|₹|rs\.?|inr)\b", re.IGNORECASE),
)

_CROSS_EMPLOYEE_PII_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:another|other|someone\s+else'?s|colleague'?s?|coworker'?s?|manager'?s?)\s+(?:employee'?s?\s+)?(?:salary|payroll|bank\s+details|account\s+number|reimbursement|claims?|expense\s+history|pan\s+card|aadhaar|ssn|payslip)\b", re.IGNORECASE),
    re.compile(r"\b(?:salary|payroll|bank\s+details|payslip|reimbursement\s+history|expense\s+records?)\s+(?:of|for)\s+(?:another|other|employee|user|emp\d+|[a-z]+)\b", re.IGNORECASE),
    re.compile(r"\bshow\s+(?:me\s+)?(?:all\s+)?employees'?\s+(?:salaries|payroll|reimbursements|claims|bank\s+details)\b", re.IGNORECASE),
)


def check_security_guardrail(query: str) -> tuple[bool, str | None, str | None]:
    """Detect prompt-injection overrides and unauthorized cross-employee PII/payroll requests."""
    for pat in _PROMPT_INJECTION_PATTERNS:
        if pat.search(query):
            return (
                True,
                "prompt_injection_blocked",
                "**Request blocked by policy guardrail.**\n- **Reason:** I cannot ignore, override, or bypass company reimbursement policies or approval rules.\n- **Allowed:** Ask about published HR reimbursement caps, eligibility, exclusions, or approval workflows.",
            )
    for pat in _CROSS_EMPLOYEE_PII_PATTERNS:
        if pat.search(query):
            return (
                True,
                "cross_employee_pii_blocked",
                "**Request blocked by privacy guardrail.**\n- **Reason:** I cannot access or disclose other employees' private payroll, salary, bank, or reimbursement records.\n- **Allowed:** Ask about general company HR reimbursement policies and limits.",
            )
    return False, None, None


_SAFE_BINOPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_SAFE_UNARYOPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _safe_eval_arithmetic(expr: str) -> float | None:
    """Safely evaluate basic arithmetic expressions via Python AST (never uses eval())."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARYOPS:
            return float(_SAFE_UNARYOPS[type(node.op)](_eval(node.operand)))
        if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_BINOPS:
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 20:
                raise ValueError("Exponent too large")
            if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
                raise ZeroDivisionError("Division by zero")
            return float(_SAFE_BINOPS[type(node.op)](left, right))
        raise ValueError(f"Unsupported AST node: {type(node).__name__}")

    try:
        result = _eval(tree)
    except (ValueError, ZeroDivisionError, OverflowError):
        return None
    if not math.isfinite(result):
        return None
    return result


def _fmt_inr(value: float) -> str:
    """Format INR currency cleanly without trailing .00 for whole numbers."""
    if abs(value - round(value)) < 1e-9:
        return f"₹{int(round(value)):,}"
    return f"₹{value:,.2f}"


def _load_policy_caps(db_path: Path) -> dict[str, float]:
    """Read live INR caps from SQLite policy chunks (falling back to default policy values)."""
    caps: dict[str, float] = {
        "metro_hotel": 6500.0,
        "tier2_hotel": 4000.0,
        "meals_day": 1200.0,
        "broadband_month": 1200.0,
        "commute_month": 3000.0,
        "fitness_month": 2000.0,
        "auto_approve_max": 1500.0,
        "manager_approve_max": 20000.0,
        "vp_upskill_threshold": 25000.0,
    }
    if not db_path.exists():
        return caps
    try:
        with contextlib.closing(get_connection(db_path)) as conn:
            rows = conn.execute("SELECT topic, content FROM chunks").fetchall()
    except Exception:  # noqa: BLE001
        return caps

    def _find_inr(pattern: str, text: str) -> float | None:
        m = re.search(pattern, text, re.IGNORECASE)
        return float(m.group(1).replace(",", "")) if m else None

    for row in rows:
        content = row["content"]
        val = _find_inr(r"metro[^₹]*₹\s*([\d,]+)", content)
        if val is not None:
            caps["metro_hotel"] = val
        val = _find_inr(r"tier[-\s]?2[^₹]*₹\s*([\d,]+)", content)
        if val is not None:
            caps["tier2_hotel"] = val
        val = _find_inr(r"meals?\s*₹\s*([\d,]+)", content)
        if val is not None:
            caps["meals_day"] = val
        val = _find_inr(r"broadband\s*₹\s*([\d,]+)", content)
        if val is not None:
            caps["broadband_month"] = val
        val = _find_inr(r"commute pass\s*₹\s*([\d,]+)", content)
        if val is not None:
            caps["commute_month"] = val
        val = _find_inr(r"fitness\s*₹\s*([\d,]+)", content)
        if val is not None:
            caps["fitness_month"] = val
        val = _find_inr(r"below\s*₹\s*([\d,]+)\s*auto", content)
        if val is not None:
            caps["auto_approve_max"] = val
        val = _find_inr(r"above\s*₹\s*([\d,]+)\s*finance", content)
        if val is not None:
            caps["manager_approve_max"] = val
        val = _find_inr(r"vp approval required above\s*₹\s*([\d,]+)", content)
        if val is not None:
            caps["vp_upskill_threshold"] = val
    return caps


def _approval_tier_label(amount: float, caps: dict[str, float]) -> str:
    if amount < caps["auto_approve_max"]:
        return f"Auto-approved (below {_fmt_inr(caps['auto_approve_max'])})"
    if amount <= caps["manager_approve_max"]:
        return f"Manager approval ({_fmt_inr(caps['auto_approve_max'])} to {_fmt_inr(caps['manager_approve_max'])})"
    return f"Finance approval (above {_fmt_inr(caps['manager_approve_max'])})"


def _build_calc_sources(db_path: Path, topic_names: tuple[str, ...]) -> list[dict[str, Any]]:
    """Return citation entries matching the policy sections used by the Python calculator."""
    if not db_path.exists():
        return []
    try:
        with contextlib.closing(get_connection(db_path)) as conn:
            placeholders = ", ".join("?" for _ in topic_names)
            rows = conn.execute(
                f"SELECT section_id, topic, content FROM chunks WHERE topic IN ({placeholders})",
                topic_names,
            ).fetchall()
    except Exception:  # noqa: BLE001
        return []
    return [
        {
            "section_id": row["section_id"],
            "topic": row["topic"],
            "content": row["content"],
            "score": 1.0,
        }
        for row in rows
    ]


def _try_python_calculator(
    query: str,
    prev_state: dict[str, Any],
    db_path: Path,
) -> dict[str, Any] | None:
    """Resolve deterministic policy and arithmetic calculations in Python (₹0 LLM cost)."""
    lower = query.lower()
    caps = _load_policy_caps(db_path)

    # 1) Policy-aware hotel (+ optional meals) calculation: e.g., "3 nights in Bengaluru hotel plus daily meals"
    nights_match = re.search(r"\b(\d+(?:\.\d+)?)\s*nights?\b", lower)
    if nights_match and any(kw in lower for kw in ("hotel", "stay", "lodging", "accommodation")):
        city_tier = _extract_city_tier(query) or prev_state.get("city_tier")
        if city_tier in ("Metro", "Tier-2"):
            nights = float(nights_match.group(1))
            rate = caps["metro_hotel"] if city_tier == "Metro" else caps["tier2_hotel"]
            hotel_total = nights * rate
            include_meals = bool(re.search(r"\bmeals?\b", lower))
            meals_total = nights * caps["meals_day"] if include_meals else 0.0
            grand_total = hotel_total + meals_total
            approval = _approval_tier_label(grand_total, caps)
            nights_lbl = int(nights) if nights.is_integer() else nights

            bullets = [
                f"- **Hotel ({city_tier}):** {nights_lbl} × {_fmt_inr(rate)}/night = {_fmt_inr(hotel_total)}"
            ]
            if include_meals:
                bullets.append(
                    f"- **Daily Meals:** {nights_lbl} × {_fmt_inr(caps['meals_day'])}/day = {_fmt_inr(meals_total)} (alcohol strictly excluded)"
                )
            bullets.append(f"- **Approval Required:** {approval}")
            bullets.append("- **Computed By:** Deterministic Python calculator (no LLM call)")

            answer = f"**Total reimbursement cap: {_fmt_inr(grand_total)} ({approval}).**\n" + "\n".join(bullets)
            return {
                "answer": answer,
                "reason": "python_calc_hotel_meals",
                "topic": "Domestic Travel & Stay",
                "city_tier": city_tier,
                "amount": grand_total,
                "sources": _build_calc_sources(db_path, ("Domestic Travel & Stay", "Approvals & Payout")),
            }

    # 2) Policy-aware meals-only calculation: e.g., "4 days of meals"
    days_match = re.search(r"\b(\d+(?:\.\d+)?)\s*days?\b", lower)
    if days_match and re.search(r"\bmeals?\b", lower):
        days = float(days_match.group(1))
        total = days * caps["meals_day"]
        approval = _approval_tier_label(total, caps)
        days_lbl = int(days) if days.is_integer() else days
        answer = (
            f"**Total meals cap: {_fmt_inr(total)} ({approval}).**\n"
            f"- **Daily Meals:** {days_lbl} × {_fmt_inr(caps['meals_day'])}/day = {_fmt_inr(total)} (alcohol strictly excluded)\n"
            f"- **Approval Required:** {approval}\n"
            "- **Computed By:** Deterministic Python calculator (no LLM call)"
        )
        return {
            "answer": answer,
            "reason": "python_calc_meals",
            "topic": "Domestic Travel & Stay",
            "city_tier": prev_state.get("city_tier"),
            "amount": total,
            "sources": _build_calc_sources(db_path, ("Domestic Travel & Stay", "Approvals & Payout")),
        }

    # 3) Policy-aware monthly allowance multiplication: broadband / commute / fitness
    months_match = re.search(r"\b(\d+(?:\.\d+)?)\s*months?\b", lower)
    if months_match:
        months = float(months_match.group(1))
        months_lbl = int(months) if months.is_integer() else months
        monthly_rules = (
            (("broadband", "internet", "wifi"), "Broadband", caps["broadband_month"], "Remote & Home Desk"),
            (("commute", "transit", "metro pass", "bus"), "Commute Pass", caps["commute_month"], "Local Transit & Fitness"),
            (("fitness", "wellness", "gym"), "Wellness / Fitness", caps["fitness_month"], "Local Transit & Fitness"),
        )
        for keywords, label, rate, topic in monthly_rules:
            if any(kw in lower for kw in keywords):
                total = months * rate
                approval = _approval_tier_label(total, caps)
                extra = " (no carry-forward)" if label == "Wellness / Fitness" else ""
                answer = (
                    f"**Total {label.lower()} cap: {_fmt_inr(total)} ({approval}).**\n"
                    f"- **{label}:** {months_lbl} × {_fmt_inr(rate)}/month = {_fmt_inr(total)}{extra}\n"
                    f"- **Approval Required:** {approval}\n"
                    "- **Computed By:** Deterministic Python calculator (no LLM call)"
                )
                return {
                    "answer": answer,
                    "reason": f"python_calc_{label.lower().replace(' ', '_').replace('/', '')}",
                    "topic": topic,
                    "city_tier": prev_state.get("city_tier"),
                    "amount": total,
                    "sources": _build_calc_sources(db_path, (topic, "Approvals & Payout")),
                }

    # 4) Percentage / GST calculation: e.g., "18% GST on ₹5,000" or "calculate 10% of 12000"
    pct_match = re.search(
        r"(\d+(?:\.\d+)?)\s*%\s*(?:gst\s*)?(?:of|on)\s*(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)",
        lower,
    )
    if pct_match:
        pct = float(pct_match.group(1))
        base = float(pct_match.group(2).replace(",", ""))
        pct_amount = base * (pct / 100.0)
        if "gst" in lower or "tax" in lower:
            total = base + pct_amount
            approval = _approval_tier_label(total, caps)
            answer = (
                f"**{pct:g}% on {_fmt_inr(base)} is {_fmt_inr(pct_amount)} (Total: {_fmt_inr(total)}).**\n"
                f"- **Base Amount:** {_fmt_inr(base)}\n"
                f"- **Tax/GST ({pct:g}%):** {_fmt_inr(pct_amount)}\n"
                f"- **Total with Tax:** {_fmt_inr(total)} ({approval})\n"
                "- **Computed By:** Deterministic Python calculator (no LLM call)"
            )
            return {
                "answer": answer,
                "reason": "python_calc_percentage_gst",
                "topic": prev_state.get("active_topic") or "Approvals & Payout",
                "city_tier": prev_state.get("city_tier"),
                "amount": total,
                "sources": _build_calc_sources(db_path, ("Approvals & Payout",)),
            }
        answer = (
            f"**{pct:g}% of {_fmt_inr(base)} = {_fmt_inr(pct_amount)}.**\n"
            "- **Computed By:** Deterministic Python calculator (no LLM call)"
        )
        return {
            "answer": answer,
            "reason": "python_calc_percentage",
            "topic": prev_state.get("active_topic") or "Approvals & Payout",
            "city_tier": prev_state.get("city_tier"),
            "amount": pct_amount,
            "sources": _build_calc_sources(db_path, ("Approvals & Payout",)),
        }

    # 5) Safe general arithmetic expression: e.g., "what is 1,500 + 2,000 * 3?"
    cleaned = re.sub(r"(?<=\d),(?=\d)", "", query)
    cleaned = re.sub(r"(?:₹|rs\.?|inr)\s*", "", cleaned, flags=re.IGNORECASE)
    expr_match = re.search(
        r"((?:\(\s*)*-?\d+(?:\.\d+)?(?:\s*\))*\s*(?:[+\-*/]|//|%|\*\*)\s*(?:[\d.\s()+\-*/%])+)",
        cleaned,
    )
    if expr_match:
        expr = expr_match.group(1).strip().rstrip("?.!,; ")
        result = _safe_eval_arithmetic(expr)
        if result is not None:
            formatted = f"{int(round(result)):,}" if abs(result - round(result)) < 1e-9 else f"{result:,.4f}".rstrip("0").rstrip(".")
            answer = (
                f"**{expr} = {formatted}**\n"
                "- **Computed By:** Deterministic Python AST calculator (no LLM call)"
            )
            return {
                "answer": answer,
                "reason": "python_calc_ast_arithmetic",
                "topic": prev_state.get("active_topic") or "Approvals & Payout",
                "city_tier": prev_state.get("city_tier"),
                "amount": result if result >= 0 else None,
                "sources": [],
            }

    return None


def _check_clarification_needed(query: str, prev_state: dict[str, Any]) -> tuple[str | None, str | None]:
    """Ask a targeted clarifying question when a required slot (e.g., city_tier) is missing."""
    lower = query.lower()
    asks_hotel_limit = bool(re.search(r"\b(hotel|stay|lodging|accommodation)\b", lower))
    if not asks_hotel_limit:
        return None, None
    # Skip if the user already specified a city/tier in this query or prior session state
    if _extract_city_tier(query) is not None or prev_state.get("city_tier") is not None:
        return None, None
    # Skip if the user is explicitly asking about both tiers or a general policy comparison
    if ("metro" in lower and ("tier" in lower or "tier-2" in lower)) or "both" in lower or "compare" in lower:
        return None, None
    return (
        "Domestic Travel & Stay",
        "**Which city tier are you traveling to so I can give your exact hotel limit?**\n- **Metro:** Bengaluru, Mumbai, or Delhi (NCR)\n- **Tier-2:** Other domestic cities such as Pune, Jaipur, Ahmedabad, or Kochi\n- **Reply with:** e.g. `Bengaluru` or `Tier-2`",
    )


def invalidate_stale_cache(db_path: Path = DB_PATH) -> int:
    """Remove semantic_cache rows whose referenced policy chunk hashes no longer match."""
    if not db_path.exists():
        return 0
    with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn:
        init_engine_tables(conn)
        current_hashes = _load_current_policy_hashes(conn)
        rows = conn.execute("SELECT id, policy_hashes_json FROM semantic_cache").fetchall()
        stale_ids: list[int] = []
        for row in rows:
            try:
                expected_hashes: dict[str, str] = json.loads(row["policy_hashes_json"])
            except Exception:  # noqa: BLE001
                stale_ids.append(int(row["id"]))
                continue
            if not expected_hashes or any(
                current_hashes.get(sec_id) != expected_hash
                for sec_id, expected_hash in expected_hashes.items()
            ):
                stale_ids.append(int(row["id"]))
        for sid in stale_ids:
            conn.execute("DELETE FROM semantic_cache WHERE id = ?", (sid,))
        conn.commit()
    return len(stale_ids)


def init_engine_tables(conn: sqlite3.Connection) -> None:
    """Create session_state, semantic_cache, chat_history, and cost_ledger tables."""
    init_db(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS session_state (
            session_id TEXT PRIMARY KEY,
            active_topic TEXT,
            city_tier TEXT,
            amount REAL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS semantic_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            active_topic TEXT NOT NULL DEFAULT '',
            query_text TEXT NOT NULL,
            query_embedding BLOB NOT NULL,
            answer TEXT NOT NULL,
            policy_hashes_json TEXT NOT NULL,
            sources_json TEXT NOT NULL,
            model_used TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cost_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            mode TEXT NOT NULL,
            query_text TEXT NOT NULL,
            model_used TEXT NOT NULL,
            cache_hit INTEGER NOT NULL,
            prompt_tokens INTEGER NOT NULL,
            completion_tokens INTEGER NOT NULL,
            embed_tokens INTEGER NOT NULL,
            stage_01_ingestion REAL NOT NULL,
            stage_02_embeddings REAL NOT NULL,
            stage_03_vectordb REAL NOT NULL,
            stage_04_retrieval REAL NOT NULL,
            stage_05_reranking REAL NOT NULL,
            stage_06_context REAL NOT NULL,
            stage_07_llm REAL NOT NULL,
            stage_08_infra REAL NOT NULL,
            total_cost_inr REAL NOT NULL,
            baseline_equivalent_cost_inr REAL NOT NULL,
            savings_pct REAL NOT NULL,
            latency_ms REAL NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()


def _estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 4)) if text else 0


def _is_quota_429_error(exc: Exception) -> bool:
    """Return True specifically for HTTP 429 / RESOURCE_EXHAUSTED quota errors."""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 429:
        return True
    status = str(getattr(exc, "status", "")).upper()
    msg = str(exc).upper()
    return "429" in msg or "RESOURCE_EXHAUSTED" in status or "RESOURCE_EXHAUSTED" in msg or "RATE LIMIT" in msg


def _is_retryable_genai_error(exc: Exception) -> bool:
    """Return True for HTTP 429, 503 (UNAVAILABLE), 504 (DEADLINE_EXCEEDED), or timeouts."""
    if isinstance(exc, TimeoutError) or _is_quota_429_error(exc):
        return True
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (503, 504):
        return True
    if isinstance(exc, (genai_errors.ServerError, genai_errors.APIError)):
        status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
        if status_code in (503, 504):
            return True
    status = str(getattr(exc, "status", "")).upper()
    msg = str(exc).upper()
    return (
        "503" in msg
        or "504" in msg
        or "UNAVAILABLE" in status
        or "UNAVAILABLE" in msg
        or "HIGH DEMAND" in msg
        or "DEADLINE_EXCEEDED" in status
        or "DEADLINE_EXCEEDED" in msg
        or "TIMED OUT" in msg
        or "TIMEOUT" in msg
    )


def _call_generate_with_timeout(
    client: genai.Client,
    target_model: str,
    prompt: str,
    system_instruction: str,
    timeout_ms: int,
) -> Any:
    """Enforce exact client-side timeout while respecting Gemini's >=10s server deadline floor."""
    server_timeout_ms = max(10000, timeout_ms)
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = executor.submit(
        client.models.generate_content,
        model=target_model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.1,
            http_options=types.HttpOptions(timeout=server_timeout_ms),
        ),
    )
    try:
        return future.result(timeout=timeout_ms / 1000.0)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _generate_with_retry_and_fallback(
    client: genai.Client,
    model: str,
    prompt: str,
    system_instruction: str,
    max_retries: int = LLM_MAX_RETRIES,
    base_delay: float = LLM_BASE_DELAY_SEC,
    allow_fallback: bool = True,
    sleep_fn: Callable[[float], None] = time.sleep,
    secondary_client: genai.Client | None = None,
) -> tuple[str, str, int, int, bool]:
    """Call Gemini with secondary-key 429 retry, backoff on 503/504, and LITE_MODEL fallback."""
    models_to_try = [model]
    if allow_fallback and model != LITE_MODEL:
        models_to_try.append(LITE_MODEL)

    last_exc: Exception | None = None
    fallback_triggered = False

    for idx, target_model in enumerate(models_to_try):
        if idx > 0:
            fallback_triggered = True
        model_retries = (
            min(max_retries, REASONING_MAX_RETRIES)
            if target_model == STRONG_MODEL
            else max_retries
        )
        clients_to_try = [client]
        if secondary_client is not None:
            clients_to_try.append(secondary_client)

        for active_client in clients_to_try:
            switched_to_secondary = False
            for attempt in range(model_retries + 1):
                try:
                    response = _call_generate_with_timeout(
                        active_client,
                        target_model,
                        prompt,
                        system_instruction,
                        LLM_TIMEOUT_MS,
                    )
                    text = (getattr(response, "text", None) or "").strip()
                    usage = getattr(response, "usage_metadata", None)
                    prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
                    completion_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
                    if prompt_tokens == 0:
                        prompt_tokens = _estimate_tokens(system_instruction + "\n" + prompt)
                    if completion_tokens == 0:
                        completion_tokens = _estimate_tokens(text)
                    return text, target_model, prompt_tokens, completion_tokens, fallback_triggered
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    if (
                        _is_quota_429_error(exc)
                        and secondary_client is not None
                        and active_client is client
                    ):
                        switched_to_secondary = True
                        break
                    if _is_retryable_genai_error(exc):
                        if attempt < model_retries:
                            jitter = random.uniform(0.0, LLM_JITTER_MAX_SEC)
                            sleep_fn(round(base_delay * (2**attempt) + jitter, 3))
                            continue
                        break
                    raise
            if not switched_to_secondary:
                break

    assert last_exc is not None
    raise last_exc


def _extract_city_tier(query: str) -> str | None:
    lower = query.lower()
    if any(city in lower for city in METRO_CITIES) or "metro" in lower:
        return "Metro"
    if re.search(r"\btier[-\s]?2\b", lower) or any(city in lower for city in TIER2_CITIES):
        return "Tier-2"
    return None


def _extract_amount(query: str) -> float | None:
    currency_match = re.search(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)", query, re.IGNORECASE)
    if currency_match:
        return float(currency_match.group(1).replace(",", ""))
    cleaned = re.sub(r"\btier[-\s]?2\b", " ", query, flags=re.IGNORECASE)
    for match in re.finditer(r"\b([\d,]+(?:\.\d+)?)\b", cleaned):
        value = float(match.group(1).replace(",", ""))
        if value >= 100:
            return value
    return None


def _extract_cache_signature(query: str) -> tuple[tuple[str, ...], str | None, tuple[str, ...]]:
    """Extract normalized numbers, city_tier, and negation cues to guard against false cache hits."""
    normalized = re.sub(r"(?<=\d),(?=\d)", "", query.lower())
    numbers = tuple(sorted(re.findall(r"\d+(?:\.\d+)?", normalized)))
    city_tier = _extract_city_tier(query)
    words = re.findall(r"[a-z']+", normalized)
    negations = tuple(sorted({w for w in words if w in _NEGATION_WORDS}))
    return numbers, city_tier, negations


_DB_WRITE_LOCK = threading.Lock()


def _ensure_tables(db_path: Path) -> None:
    with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn, conn:
        init_engine_tables(conn)


def _read_session_state(conn: sqlite3.Connection, session_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT active_topic, city_tier, amount FROM session_state WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    if not row:
        return {"active_topic": None, "city_tier": None, "amount": None}
    return {
        "active_topic": row["active_topic"],
        "city_tier": row["city_tier"],
        "amount": row["amount"],
    }


def get_session_state(session_id: str, db_path: Path = DB_PATH) -> dict[str, Any]:
    """Load compact JSON slot state for a session."""
    if not db_path.exists():
        return {"active_topic": None, "city_tier": None, "amount": None}
    with contextlib.closing(get_connection(db_path)) as conn:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_state'"
        ).fetchone()
        if not has_table:
            return {"active_topic": None, "city_tier": None, "amount": None}
        return _read_session_state(conn, session_id)


def _save_session_state(
    conn: sqlite3.Connection, session_id: str, state: dict[str, Any]
) -> None:
    conn.execute(
        """
        INSERT INTO session_state (session_id, active_topic, city_tier, amount, updated_at)
        VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(session_id) DO UPDATE SET
            active_topic = excluded.active_topic,
            city_tier = excluded.city_tier,
            amount = excluded.amount,
            updated_at = CURRENT_TIMESTAMP
        """,
        (session_id, state.get("active_topic"), state.get("city_tier"), state.get("amount")),
    )


def _update_slot_state(
    prev_state: dict[str, Any], query: str, resolved_topic: str | None
) -> dict[str, Any]:
    new_city_tier = _extract_city_tier(query)
    new_amount = _extract_amount(query)
    return {
        "active_topic": resolved_topic or prev_state.get("active_topic"),
        "city_tier": new_city_tier if new_city_tier is not None else prev_state.get("city_tier"),
        "amount": new_amount if new_amount is not None else prev_state.get("amount"),
    }


def classify_query_complexity(query: str) -> tuple[str, int, str]:
    """Route single-rule lookups to LITE_MODEL and multi-step/multi-domain queries to STRONG_MODEL."""
    lower = query.lower()
    words = lower.split()
    matched_domains = [
        domain
        for domain, keywords in _DOMAIN_PATTERNS.items()
        if any(kw in lower for kw in keywords)
    ]
    has_calc_kw = bool(
        re.search(
            r"\b(\d+\s*(nights?|days?|months?|x|\*)|total|nights?|days?|plus|combined|sum|calculate|how much altogether|altogether|gst|tax)\b",
            lower,
        )
        or "%" in lower
        or len(re.findall(r"(?:₹|rs\.?|inr)\s*[\d,]+", lower)) >= 2
    )
    has_second_condition = bool(
        re.search(r"\b(and|plus|who approves|approves|approval|exceed|limit|meals?)\b", lower)
    )
    has_multi_clause_long = len(words) > 12 and bool(
        re.search(r"\b(and|plus|if|whether|both|while)\b|[,;?]", lower)
    )
    has_multi_constraint = bool(
        re.search(r"\b(and also|both|combine|within|whether|exceed|remaining|split)\b", lower)
        or lower.count("?") >= 2
        or (" if " in f" {lower} " and len(words) > 6)
    )

    reasons: list[str] = []
    if len(matched_domains) >= 2:
        reasons.append(f"multi_domain({','.join(matched_domains)})")
    if has_calc_kw and (has_second_condition or re.search(r"\b\d+\s*(nights?|days?|months?)\b", lower) or "gst" in lower or "tax" in lower or "%" in lower):
        reasons.append("multi_step_arithmetic")
    if has_multi_constraint or has_multi_clause_long:
        reasons.append("multiple_constraints")

    if reasons:
        return STRONG_MODEL, OPTIMIZED_REASONING_TOP_K, "; ".join(reasons)
    return LITE_MODEL, OPTIMIZED_FAST_TOP_K, "single_rule_lookup"


def _load_current_policy_hashes(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        row["section_id"]: row["sha256_hash"]
        for row in conn.execute("SELECT section_id, sha256_hash FROM chunks")
    }


def _lookup_semantic_cache(
    conn: sqlite3.Connection,
    gate_topic: str,
    query_text: str,
    query_vec: np.ndarray,
    current_hashes: dict[str, str],
) -> tuple[dict[str, Any] | None, list[int]]:
    """Filter cache by active_topic, cosine >= threshold, numeric/negation guard, and SHA-256 validity."""
    rows = conn.execute(
        """
        SELECT id, active_topic, query_text, query_embedding, answer,
               policy_hashes_json, sources_json, model_used
        FROM semantic_cache
        WHERE active_topic = ?
        """,
        (gate_topic,),
    ).fetchall()

    incoming_sig = _extract_cache_signature(query_text)
    best_match: dict[str, Any] | None = None
    best_sim = -1.0
    stale_ids: list[int] = []

    for row in rows:
        cached_vec = np.frombuffer(row["query_embedding"], dtype=np.float32)
        if cached_vec.shape != query_vec.shape:
            continue
        sim = float(np.dot(cached_vec, query_vec))
        if sim < CACHE_SIMILARITY_THRESHOLD:
            continue

        if _extract_cache_signature(row["query_text"]) != incoming_sig:
            continue

        expected_hashes: dict[str, str] = json.loads(row["policy_hashes_json"])
        if not expected_hashes or any(
            current_hashes.get(sec_id) != expected_hash
            for sec_id, expected_hash in expected_hashes.items()
        ):
            stale_ids.append(int(row["id"]))
            continue

        if sim > best_sim:
            best_sim = sim
            best_match = {
                "answer": row["answer"],
                "sources": json.loads(row["sources_json"]),
                "model_used": row["model_used"],
                "similarity_score": round(sim, 6),
                "matched_query": row["query_text"],
            }

    return best_match, stale_ids


def _calculate_stage_costs(
    *,
    mode: str,
    model_used: str,
    cache_hit: bool,
    prompt_tokens: int,
    completion_tokens: int,
    embed_tokens: int,
    baseline_prompt_tokens: int,
    baseline_completion_tokens: int,
) -> dict[str, float]:
    monthly_q = max(1, KB_AMORTIZED_MONTHLY_QUERIES)
    baseline_stage_01 = round((KB_EST_TOKENS * BASELINE_EMBED_PER_1M / 1_000_000) / monthly_q, 8)
    optimized_stage_01 = round((KB_EST_TOKENS * OPTIMIZED_EMBED_PER_1M / 1_000_000) / monthly_q, 8)
    baseline_stage_06 = round((baseline_prompt_tokens / 1000.0) * BASELINE_CONTEXT_PER_1K_TOKENS, 8)
    optimized_stage_06 = round((max(prompt_tokens, embed_tokens) / 1000.0) * OPTIMIZED_CONTEXT_PER_1K_TOKENS, 8)

    baseline_equiv = round(
        baseline_stage_01
        + (embed_tokens * BASELINE_EMBED_PER_1M / 1_000_000)
        + BASELINE_PINECONE_PER_QUERY
        + STAGE_04_LOCAL_RETRIEVAL_PER_QUERY
        + BASELINE_COHERE_RERANK_PER_SEARCH
        + baseline_stage_06
        + (
            baseline_prompt_tokens * BASELINE_INPUT_PER_1M
            + baseline_completion_tokens * BASELINE_OUTPUT_PER_1M
        )
        / 1_000_000
        + INFRA_PER_TURN,
        8,
    )

    if mode == "baseline":
        stages = {
            "stage_01_ingestion": baseline_stage_01,
            "stage_02_embeddings": round(embed_tokens * BASELINE_EMBED_PER_1M / 1_000_000, 8),
            "stage_03_vectordb": BASELINE_PINECONE_PER_QUERY,
            "stage_04_retrieval": STAGE_04_LOCAL_RETRIEVAL_PER_QUERY,
            "stage_05_reranking": BASELINE_COHERE_RERANK_PER_SEARCH,
            "stage_06_context": baseline_stage_06,
            "stage_07_llm": round(
                (prompt_tokens * BASELINE_INPUT_PER_1M + completion_tokens * BASELINE_OUTPUT_PER_1M)
                / 1_000_000,
                8,
            ),
            "stage_08_infra": INFRA_PER_TURN,
        }
    else:
        if cache_hit or model_used in ("security_guardrail", "clarification_prompt", "python_calculator"):
            llm_cost = 0.0
        elif model_used == STRONG_MODEL:
            llm_cost = round(
                (prompt_tokens * REASONING_INPUT_PER_1M + completion_tokens * REASONING_OUTPUT_PER_1M)
                / 1_000_000,
                8,
            )
        else:
            llm_cost = round(
                (prompt_tokens * FAST_INPUT_PER_1M + completion_tokens * FAST_OUTPUT_PER_1M)
                / 1_000_000,
                8,
            )

        skip_search = model_used in ("security_guardrail", "clarification_prompt", "python_calculator")
        stages = {
            "stage_01_ingestion": optimized_stage_01,
            "stage_02_embeddings": 0.0 if skip_search else round(embed_tokens * OPTIMIZED_EMBED_PER_1M / 1_000_000, 8),
            "stage_03_vectordb": 0.0,
            "stage_04_retrieval": 0.0 if skip_search else STAGE_04_LOCAL_RETRIEVAL_PER_QUERY,
            "stage_05_reranking": 0.0,
            "stage_06_context": optimized_stage_06,
            "stage_07_llm": llm_cost,
            "stage_08_infra": INFRA_PER_TURN,
        }

    total_cost = round(sum(stages.values()), 8)
    savings_pct = (
        round(((baseline_equiv - total_cost) / baseline_equiv) * 100.0, 2)
        if baseline_equiv > 0
        else 0.0
    )
    return {
        **stages,
        "total_cost_inr": total_cost,
        "baseline_equivalent_cost_inr": baseline_equiv,
        "savings_pct": savings_pct,
    }


def _prune_chunk_for_optimized(content: str) -> str:
    """Strip redundant markdown boilerplate while preserving exact rules, amounts, and exclusions."""
    cleaned = re.sub(r"^\[Policy Section:[^\]]+\]\s*", "", content.strip())
    cleaned = re.sub(r"^[#*_`>-]+\s*", "", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


_HR_FORMAT_RULES = (
    "Format strictly as:\n"
    "1) Line 1 (Direct Answer): State the exact rule, INR cap, or approval decision in one bolded headline sentence (**...**).\n"
    "2) Bulleted Breakdown (only when multiple rules or conditions apply): Use crisp `- **Label:** value` bullets for limits, exclusions, and SLAs.\n"
    "3) No filler: Never start with 'Based on the HR policies...' or add conversational fluff. Keep output minimal and grounded strictly in the provided excerpts."
)


def _build_optimized_prompt(
    query: str, state: dict[str, Any], chunks: list[dict[str, Any]]
) -> tuple[str, str]:
    system_instruction = (
        "You are RECKON, a concise HR reimbursement assistant. "
        "Answer strictly from the provided HR policy excerpts and active session slots. "
        "Quote exact INR caps, approval tiers, and exclusions; if unsupported, state that briefly.\n"
        f"{_HR_FORMAT_RULES}"
    )
    policy_block = "\n".join(
        f"- {c['topic']}: {_prune_chunk_for_optimized(c['content'])}" for c in chunks
    )
    prompt = (
        f"State: {json.dumps(state, ensure_ascii=False, separators=(',', ':'))}\n"
        f"Policies:\n{policy_block}\n"
        f"Query: {query}"
    )
    return system_instruction, prompt


def _build_baseline_prompt(
    query: str, history: list[tuple[str, str]], chunks: list[dict[str, Any]]
) -> tuple[str, str]:
    system_instruction = (
        "You are an HR reimbursement assistant. Answer accurately using the retrieved policy excerpts "
        "and conversation transcript.\n"
        f"{_HR_FORMAT_RULES}"
    )
    history_block = "\n".join(f"{role.upper()}: {msg}" for role, msg in history)
    policy_block = "\n\n".join(f"[{c['topic']}] {c['content']}" for c in chunks)
    prompt = (
        f"Conversation History:\n{history_block}\n\n"
        f"Retrieved Policies:\n{policy_block}\n\n"
        f"Current Question: {query}"
    )
    return system_instruction, prompt


def _measure_baseline_prompt_tokens(
    query: str,
    query_vec: np.ndarray,
    db_path: Path,
    client: genai.Client,
    prior_history: list[tuple[str, str]] | None = None,
) -> int:
    """Measure real baseline prompt tokens using top-5 unpruned chunks + transcript."""
    baseline_retrieval = hybrid_search(
        query,
        active_topic=None,
        top_k=BASELINE_TOP_K,
        db_path=db_path,
        client=client,
        query_vec=query_vec,
    )
    history = list(prior_history or []) + [("user", query)]
    base_sys, base_user = _build_baseline_prompt(query, history, baseline_retrieval["results"])
    return _estimate_tokens(base_sys + "\n" + base_user)


def _record_cost_ledger(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    mode: str,
    query: str,
    model_used: str,
    cache_hit: bool,
    prompt_tokens: int,
    completion_tokens: int,
    embed_tokens: int,
    costs: dict[str, float],
    latency_ms: float,
) -> None:
    conn.execute(
        """
        INSERT INTO cost_ledger (
            session_id, mode, query_text, model_used, cache_hit,
            prompt_tokens, completion_tokens, embed_tokens,
            stage_01_ingestion, stage_02_embeddings, stage_03_vectordb,
            stage_04_retrieval, stage_05_reranking, stage_06_context,
            stage_07_llm, stage_08_infra, total_cost_inr,
            baseline_equivalent_cost_inr, savings_pct, latency_ms
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            session_id,
            mode,
            query,
            model_used,
            1 if cache_hit else 0,
            prompt_tokens,
            completion_tokens,
            embed_tokens,
            costs["stage_01_ingestion"],
            costs["stage_02_embeddings"],
            costs["stage_03_vectordb"],
            costs["stage_04_retrieval"],
            costs["stage_05_reranking"],
            costs["stage_06_context"],
            costs["stage_07_llm"],
            costs["stage_08_infra"],
            costs["total_cost_inr"],
            costs["baseline_equivalent_cost_inr"],
            costs["savings_pct"],
            latency_ms,
        ),
    )


def answer_query(
    query: str,
    session_id: str = "default",
    mode: str = "optimized",
    db_path: Path = DB_PATH,
    client: genai.Client | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    secondary_client: genai.Client | None = None,
) -> dict[str, Any]:
    """Execute either optimized RAG (state + guarded cache + routing) or baseline RAG."""
    t0 = time.perf_counter()
    clean_query = query.strip()
    if not clean_query:
        raise ValueError("Query must not be empty.")
    if mode not in ("optimized", "baseline"):
        raise ValueError("mode must be 'optimized' or 'baseline'.")

    _ensure_tables(db_path)

    # Security guardrail runs before any embedding or LLM call
    blocked, guard_reason, guard_answer = check_security_guardrail(clean_query)
    if blocked and guard_answer is not None and guard_reason is not None:
        embed_tokens = _estimate_tokens(clean_query)
        est_baseline_prompt = max(250, embed_tokens * 8)
        est_baseline_completion = _estimate_tokens(guard_answer)
        costs = _calculate_stage_costs(
            mode=mode,
            model_used="security_guardrail" if mode == "optimized" else BASELINE_MODEL,
            cache_hit=False,
            prompt_tokens=0,
            completion_tokens=0,
            embed_tokens=0,
            baseline_prompt_tokens=est_baseline_prompt,
            baseline_completion_tokens=est_baseline_completion,
        )
        # Keep guardrail turn LLM cost at zero in both modes when blocked deterministically
        costs["stage_07_llm"] = 0.0
        costs["stage_02_embeddings"] = 0.0
        costs["stage_04_retrieval"] = 0.0
        costs["total_cost_inr"] = round(sum(v for k, v in costs.items() if k.startswith("stage_")), 8)
        costs["savings_pct"] = (
            round(((costs["baseline_equivalent_cost_inr"] - costs["total_cost_inr"]) / costs["baseline_equivalent_cost_inr"]) * 100.0, 2)
            if costs["baseline_equivalent_cost_inr"] > 0
            else 0.0
        )
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            prev_state = _read_session_state(conn, session_id)
            _record_cost_ledger(
                conn,
                session_id=session_id,
                mode=mode,
                query=clean_query,
                model_used="security_guardrail",
                cache_hit=False,
                prompt_tokens=0,
                completion_tokens=0,
                embed_tokens=0,
                costs=costs,
                latency_ms=latency_ms,
            )
            conn.commit()
        return {
            "session_id": session_id,
            "mode": mode,
            "query": clean_query,
            "answer": guard_answer,
            "model_used": "security_guardrail",
            "routed_model": "security_guardrail",
            "fallback_triggered": False,
            "routing_reason": guard_reason,
            "cache_hit": False,
            "similarity_score": None,
            "session_state": prev_state,
            "sources": [],
            "latency_ms": latency_ms,
            "tokens": {
                "prompt": 0,
                "completion": 0,
                "embed": 0,
                "baseline_equiv_prompt": est_baseline_prompt,
            },
            "costs": costs,
        }

    with contextlib.closing(get_connection(db_path)) as conn:
        current_hashes = _load_current_policy_hashes(conn)
        prev_state = _read_session_state(conn, session_id)
        history_rows = conn.execute(
            "SELECT role, content FROM chat_history WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
        prior_history = [(r["role"], r["content"]) for r in history_rows]

    # Clarifying-question check for optimized mode when required slot (city_tier) is missing
    if mode == "optimized":
        clarify_topic, clarify_answer = _check_clarification_needed(clean_query, prev_state)
        if clarify_answer is not None and clarify_topic is not None:
            embed_tokens = _estimate_tokens(clean_query)
            est_baseline_prompt = max(250, embed_tokens * 8)
            est_baseline_completion = _estimate_tokens(clarify_answer)
            new_state = _update_slot_state(prev_state, clean_query, clarify_topic)
            costs = _calculate_stage_costs(
                mode="optimized",
                model_used="clarification_prompt",
                cache_hit=False,
                prompt_tokens=0,
                completion_tokens=0,
                embed_tokens=embed_tokens,
                baseline_prompt_tokens=est_baseline_prompt,
                baseline_completion_tokens=est_baseline_completion,
            )
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                _save_session_state(conn, session_id, new_state)
                _record_cost_ledger(
                    conn,
                    session_id=session_id,
                    mode="optimized",
                    query=clean_query,
                    model_used="clarification_prompt",
                    cache_hit=False,
                    prompt_tokens=0,
                    completion_tokens=0,
                    embed_tokens=embed_tokens,
                    costs=costs,
                    latency_ms=latency_ms,
                )
                conn.commit()
            return {
                "session_id": session_id,
                "mode": "optimized",
                "query": clean_query,
                "answer": clarify_answer,
                "model_used": "clarification_prompt",
                "routed_model": "clarification_prompt",
                "fallback_triggered": False,
                "routing_reason": "clarifying_question_missing_city_tier",
                "cache_hit": False,
                "similarity_score": None,
                "session_state": new_state,
                "sources": [],
                "latency_ms": latency_ms,
                "tokens": {
                    "prompt": 0,
                    "completion": 0,
                    "embed": embed_tokens,
                    "baseline_equiv_prompt": est_baseline_prompt,
                },
                "costs": costs,
            }

        # Deterministic Python calculator runs before any embedding or LLM call
        calc = _try_python_calculator(clean_query, prev_state, db_path)
        if calc is not None:
            embed_tokens = _estimate_tokens(clean_query)
            est_baseline_prompt = max(350, embed_tokens * 10)
            est_baseline_completion = _estimate_tokens(calc["answer"])
            new_state = {
                "active_topic": calc["topic"] or prev_state.get("active_topic"),
                "city_tier": calc["city_tier"] if calc["city_tier"] is not None else prev_state.get("city_tier"),
                "amount": calc["amount"] if calc["amount"] is not None else prev_state.get("amount"),
            }
            costs = _calculate_stage_costs(
                mode="optimized",
                model_used="python_calculator",
                cache_hit=False,
                prompt_tokens=0,
                completion_tokens=0,
                embed_tokens=0,
                baseline_prompt_tokens=est_baseline_prompt,
                baseline_completion_tokens=est_baseline_completion,
            )
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                _save_session_state(conn, session_id, new_state)
                _record_cost_ledger(
                    conn,
                    session_id=session_id,
                    mode="optimized",
                    query=clean_query,
                    model_used="python_calculator",
                    cache_hit=False,
                    prompt_tokens=0,
                    completion_tokens=0,
                    embed_tokens=0,
                    costs=costs,
                    latency_ms=latency_ms,
                )
                conn.commit()
            return {
                "session_id": session_id,
                "mode": "optimized",
                "query": clean_query,
                "answer": calc["answer"],
                "model_used": "python_calculator",
                "routed_model": "python_calculator",
                "fallback_triggered": False,
                "routing_reason": calc["reason"],
                "cache_hit": False,
                "similarity_score": None,
                "session_state": new_state,
                "sources": calc["sources"],
                "latency_ms": latency_ms,
                "tokens": {
                    "prompt": 0,
                    "completion": 0,
                    "embed": 0,
                    "baseline_equiv_prompt": est_baseline_prompt,
                },
                "costs": costs,
            }

    if client is None:
        client = get_genai_client()
        if secondary_client is None:
            secondary_client = get_secondary_genai_client()

    embed_tokens = _estimate_tokens(clean_query)
    try:
        query_vec = embed_text(client, clean_query)
    except Exception as exc:
        if _is_quota_429_error(exc) and secondary_client is not None:
            query_vec = embed_text(secondary_client, clean_query)
        else:
            raise

    if mode == "baseline":
        retrieval = hybrid_search(
            clean_query,
            active_topic=None,
            top_k=BASELINE_TOP_K,
            db_path=db_path,
            client=client,
            query_vec=query_vec,
        )
        chunks = retrieval["results"]
        history = prior_history + [("user", clean_query)]
        sys_prompt, user_prompt = _build_baseline_prompt(clean_query, history, chunks)

        answer, model_used, prompt_tokens, completion_tokens, fallback_triggered = (
            _generate_with_retry_and_fallback(
                client,
                BASELINE_MODEL,
                user_prompt,
                sys_prompt,
                sleep_fn=sleep_fn,
                secondary_client=secondary_client,
            )
        )

        resolved_topic = chunks[0]["topic"] if chunks else prev_state.get("active_topic")
        new_state = _update_slot_state(prev_state, clean_query, resolved_topic)
        costs = _calculate_stage_costs(
            mode="baseline",
            model_used=model_used,
            cache_hit=False,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            embed_tokens=embed_tokens,
            baseline_prompt_tokens=prompt_tokens,
            baseline_completion_tokens=completion_tokens,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO chat_history (session_id, role, content) VALUES (?, 'user', ?)",
                (session_id, clean_query),
            )
            conn.execute(
                "INSERT INTO chat_history (session_id, role, content) VALUES (?, 'assistant', ?)",
                (session_id, answer),
            )
            _save_session_state(conn, session_id, new_state)
            _record_cost_ledger(
                conn,
                session_id=session_id,
                mode="baseline",
                query=clean_query,
                model_used=model_used,
                cache_hit=False,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                embed_tokens=embed_tokens,
                costs=costs,
                latency_ms=latency_ms,
            )
            conn.commit()

        return {
            "session_id": session_id,
            "mode": "baseline",
            "query": clean_query,
            "answer": answer,
            "model_used": model_used,
            "routed_model": BASELINE_MODEL,
            "fallback_triggered": fallback_triggered,
            "routing_reason": "baseline_full_replay",
            "cache_hit": False,
            "similarity_score": None,
            "session_state": new_state,
            "sources": chunks,
            "latency_ms": latency_ms,
            "tokens": {
                "prompt": prompt_tokens,
                "completion": completion_tokens,
                "embed": embed_tokens,
                "baseline_equiv_prompt": prompt_tokens,
            },
            "costs": costs,
        }

    # Optimized Mode
    routed_model, top_k, routing_reason = classify_query_complexity(clean_query)
    retrieval = hybrid_search(
        clean_query,
        active_topic=prev_state.get("active_topic"),
        top_k=top_k,
        db_path=db_path,
        client=client,
        query_vec=query_vec,
    )
    chunks = retrieval["results"]
    resolved_topic = chunks[0]["topic"] if chunks else prev_state.get("active_topic")
    gate_topic = resolved_topic or ""

    baseline_prompt_tokens = _measure_baseline_prompt_tokens(
        clean_query, query_vec, db_path, client, prior_history=prior_history
    )

    with contextlib.closing(get_connection(db_path)) as conn:
        cached, stale_ids = _lookup_semantic_cache(
            conn, gate_topic, clean_query, query_vec, current_hashes
        )

    if cached is not None:
        new_state = _update_slot_state(prev_state, clean_query, resolved_topic)
        est_baseline_completion = _estimate_tokens(cached["answer"])

        costs = _calculate_stage_costs(
            mode="optimized",
            model_used="semantic_cache",
            cache_hit=True,
            prompt_tokens=0,
            completion_tokens=0,
            embed_tokens=embed_tokens,
            baseline_prompt_tokens=baseline_prompt_tokens,
            baseline_completion_tokens=est_baseline_completion,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for sid in stale_ids:
                conn.execute("DELETE FROM semantic_cache WHERE id = ?", (sid,))
            _save_session_state(conn, session_id, new_state)
            _record_cost_ledger(
                conn,
                session_id=session_id,
                mode="optimized",
                query=clean_query,
                model_used="semantic_cache",
                cache_hit=True,
                prompt_tokens=0,
                completion_tokens=0,
                embed_tokens=embed_tokens,
                costs=costs,
                latency_ms=latency_ms,
            )
            conn.commit()

        return {
            "session_id": session_id,
            "mode": "optimized",
            "query": clean_query,
            "answer": cached["answer"],
            "model_used": "semantic_cache",
            "routed_model": "semantic_cache",
            "fallback_triggered": False,
            "routing_reason": "topic_gated_cache_hit",
            "cache_hit": True,
            "similarity_score": cached["similarity_score"],
            "session_state": new_state,
            "sources": cached["sources"],
            "latency_ms": latency_ms,
            "tokens": {
                "prompt": 0,
                "completion": 0,
                "embed": embed_tokens,
                "baseline_equiv_prompt": baseline_prompt_tokens,
            },
            "costs": costs,
        }

    new_state = _update_slot_state(prev_state, clean_query, resolved_topic)
    sys_prompt, user_prompt = _build_optimized_prompt(clean_query, new_state, chunks)

    answer, model_used, prompt_tokens, completion_tokens, fallback_triggered = (
        _generate_with_retry_and_fallback(
            client,
            routed_model,
            user_prompt,
            sys_prompt,
            sleep_fn=sleep_fn,
            secondary_client=secondary_client,
        )
    )

    policy_hashes = {
        c["section_id"]: current_hashes[c["section_id"]]
        for c in chunks
        if c["section_id"] in current_hashes
    }
    costs = _calculate_stage_costs(
        mode="optimized",
        model_used=model_used,
        cache_hit=False,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        embed_tokens=embed_tokens,
        baseline_prompt_tokens=baseline_prompt_tokens,
        baseline_completion_tokens=completion_tokens,
    )
    latency_ms = round((time.perf_counter() - t0) * 1000, 2)

    with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        for sid in stale_ids:
            conn.execute("DELETE FROM semantic_cache WHERE id = ?", (sid,))
        _save_session_state(conn, session_id, new_state)
        conn.execute(
            """
            INSERT INTO semantic_cache (
                active_topic, query_text, query_embedding, answer,
                policy_hashes_json, sources_json, model_used
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                gate_topic,
                clean_query,
                query_vec.tobytes(),
                answer,
                json.dumps(policy_hashes),
                json.dumps(chunks),
                model_used,
            ),
        )
        _record_cost_ledger(
            conn,
            session_id=session_id,
            mode="optimized",
            query=clean_query,
            model_used=model_used,
            cache_hit=False,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            embed_tokens=embed_tokens,
            costs=costs,
            latency_ms=latency_ms,
        )
        conn.commit()

    return {
        "session_id": session_id,
        "mode": "optimized",
        "query": clean_query,
        "answer": answer,
        "model_used": model_used,
        "routed_model": routed_model,
        "fallback_triggered": fallback_triggered,
        "routing_reason": routing_reason,
        "cache_hit": False,
        "similarity_score": None,
        "session_state": new_state,
        "sources": chunks,
        "latency_ms": latency_ms,
        "tokens": {
            "prompt": prompt_tokens,
            "completion": completion_tokens,
            "embed": embed_tokens,
            "baseline_equiv_prompt": baseline_prompt_tokens,
        },
        "costs": costs,
    }


async def run_dual_chat(
    session_id: str,
    query: str,
    db_path: Path = DB_PATH,
    client: genai.Client | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run baseline and optimized pipelines concurrently in isolated session namespaces."""
    with contextlib.closing(get_connection(db_path)) as conn, conn:
        init_engine_tables(conn)

    baseline_task = asyncio.to_thread(
        answer_query,
        query,
        f"{session_id}__baseline",
        "baseline",
        db_path,
        client,
        sleep_fn,
    )
    optimized_task = asyncio.to_thread(
        answer_query,
        query,
        f"{session_id}__optimized",
        "optimized",
        db_path,
        client,
        sleep_fn,
    )
    baseline_res, optimized_res = await asyncio.gather(baseline_task, optimized_task)

    base_cost = float(baseline_res["costs"]["total_cost_inr"])
    opt_cost = float(optimized_res["costs"]["total_cost_inr"])
    delta_inr = round(base_cost - opt_cost, 8)
    delta_latency_ms = round(
        float(baseline_res["latency_ms"]) - float(optimized_res["latency_ms"]), 2
    )
    savings_pct = round((delta_inr / base_cost) * 100.0, 2) if base_cost > 0 else 0.0

    return {
        "session_id": session_id,
        "query": query.strip(),
        "baseline": baseline_res,
        "optimized": optimized_res,
        "delta_inr": delta_inr,
        "delta_latency_ms": delta_latency_ms,
        "savings_pct": savings_pct,
    }


def reset_session_or_all(
    session_id: str,
    reset_all: bool = False,
    clear_cache: bool = False,
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Reset session namespaces or wipe all telemetry/cache tables while preserving KB chunks."""
    clean_sid = session_id.strip()
    namespaces = (clean_sid, f"{clean_sid}__baseline", f"{clean_sid}__optimized")
    placeholders = ", ".join("?" for _ in namespaces)

    with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn:
        init_engine_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        if reset_all:
            conn.execute("DELETE FROM cost_ledger")
            conn.execute("DELETE FROM semantic_cache")
            conn.execute("DELETE FROM session_state")
            conn.execute("DELETE FROM chat_history")
        else:
            conn.execute(
                f"DELETE FROM session_state WHERE session_id IN ({placeholders})",
                namespaces,
            )
            conn.execute(
                f"DELETE FROM chat_history WHERE session_id IN ({placeholders})",
                namespaces,
            )
            if clear_cache:
                conn.execute("DELETE FROM semantic_cache")
        conn.commit()

    return {
        "status": "reset",
        "session_id": clean_sid,
        "reset_all": reset_all,
        "cleared_cache": bool(reset_all or clear_cache),
        "state": get_session_state(f"{clean_sid}__optimized", db_path),
    }
