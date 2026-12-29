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
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

import numpy as np
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

try:
    from backend import trip_memory, understanding
    from backend.config import (
        BAND_A_LOCATIONS,
        BAND_B_LOCATIONS,
        BAND_C_LOCATIONS,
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
        USD_TO_INR,
    )
    from backend.ingest import (
        embed_text,
        get_connection,
        get_genai_client,
        get_secondary_genai_client,
        init_db,
    )
    from backend.retrieval import hybrid_search
    from backend.policy import domestic_breakdown, policy_sections, section_number, transport_sections, unsupported_question
except ImportError:
    import trip_memory
    import understanding
    from config import (
        BAND_A_LOCATIONS,
        BAND_B_LOCATIONS,
        BAND_C_LOCATIONS,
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
        USD_TO_INR,
    )
    from ingest import (
        embed_text,
        get_connection,
        get_genai_client,
        get_secondary_genai_client,
        init_db,
    )
    from retrieval import hybrid_search
    from policy import domestic_breakdown, policy_sections, section_number, transport_sections, unsupported_question

TOPIC_TRAVEL = "Domestic & International Business Travel & Stay Reimbursement"
TOPIC_APPROVALS = "Approvals, Payouts, Receipts & Exceptions"

_ITINERARY_STATE_KEY = "pending_itinerary"


_TRIP_LOCATIONS = understanding.LOCATIONS
_TRIP_PLACE = understanding.PLACE
_TRIP_WORD_NUMBERS = "one two three four five six seven eight nine ten eleven twelve".split()
_TRIP_NUMBER = r"(?:\d{1,4}|" + "|".join(_TRIP_WORD_NUMBERS) + r")"
_TRIP_COUNT = rf"({_TRIP_NUMBER})\s+(?:(hotel|meal|business|eligible)\s+)?(weeks?|days?|nights?)\b"
_HOTEL_ONLY = r"\b(?:hotels? only|only hotels?|(?:without|no|exclude|excluding) (?:meals?|per diem|food))\b"
_HOTEL_LOOKUP = r"\bhotel\s+(?:caps?|rates?|limits?)\b"


def _trip_number(value: str) -> int:
    return int(value) if value.isdigit() else _TRIP_WORD_NUMBERS.index(value) + 1


def _parse_itinerary(query: str) -> dict[str, Any] | None:
    """Bind quantities to destinations within travel clauses."""
    text = re.sub(r"\baand\b", "and", query.lower())
    text = re.sub(rf"\bmeals? for ({_TRIP_NUMBER}) days?\b", r"\1 meal days", text)
    indian_cities = "|".join(map(re.escape, METRO_CITIES + TIER2_CITIES))
    text = re.sub(rf"\b({indian_cities}),\s*india\b", r"\1", text)
    if not re.search(r"\b(?:trip|travel|itinerary|stay\w*|spend|hotel|weeks?|days?|nights?)\b", text):
        return None
    legs: dict[str, dict[str, Any]] = {}

    def get_leg(place: str) -> dict[str, Any]:
        name = _extract_location_token(place) if place in _TRIP_LOCATIONS else None
        name = name or place
        return legs.setdefault(name, {"location": name, "counts": {}})

    for place in re.finditer(rf"(?<![\w-])(?:{_TRIP_PLACE})(?![\w-])", text):
        get_leg(place[0])

    # A count group ends at its own destination. Multiple counts can precede it.
    place_pattern = rf"(?:{_TRIP_PLACE})(?![\w-])|[a-z][a-z'-]*(?: [a-z][a-z'-]*){{0,2}}?(?=\s*(?:[,.;?!]|$|\band\b))"
    for match in re.finditer(rf"\b(?:a few|several|some)\s+(?:days?|weeks?|nights?)\s+in\s+({place_pattern})", text):
        get_leg(match[1])
    group_pattern = (rf"(?<![\w.+-])(?P<counts>{_TRIP_COUNT}(?:\s*(?:,|and)\s*{_TRIP_COUNT})*)"
                     rf"\s+(?:(?P<each>each)\s+)?(?:in|at)\s+(?P<place>{place_pattern})")
    conflict = False
    previous_unit = None
    previous_end = None
    for group in re.finditer(group_pattern, text):
        if previous_end is not None and previous_unit:
            # Ellipsis only inherits the unit in a directly coordinated clause.
            between = text[previous_end:group.start()]
            brief = re.match(rf"\s*(?:,|and)\s*({_TRIP_NUMBER})\s+in\s+({_TRIP_PLACE})(?![\w-])", between)
            if brief:
                get_leg(brief[2])["counts"].setdefault(previous_unit, _trip_number(brief[1]))
        destinations = [group['place']]
        if group['each']:
            tail = text[group.end():]
            while extra := re.match(rf"\s*(?:,\s*(?:and\s+)?|and\s+)({_TRIP_PLACE})(?![\w-])", tail):
                destinations.append(extra[1])
                tail = tail[extra.end():]
        for destination in destinations:
            counts = get_leg(destination)['counts']
            for count, qualifier, unit in re.findall(_TRIP_COUNT, group['counts']):
                unit = unit.rstrip('s')
                key = 'meal_days' if unit == 'day' and qualifier in ('meal', 'eligible') else unit
                value = _trip_number(count)
                if key in counts and counts[key] != value:
                    conflict = True
                counts[key] = value
                previous_unit = key
        previous_end = group.end()
    if previous_end is not None and previous_unit:
        brief = re.match(rf"\s*(?:,|and)\s*({_TRIP_NUMBER})\s+in\s+({_TRIP_PLACE})(?![\w-])", text[previous_end:])
        if brief:
            get_leg(brief[2])["counts"].setdefault(previous_unit, _trip_number(brief[1]))

    for match in re.finditer(rf"(?<![\w-])({_TRIP_PLACE})\s+for\s+{_TRIP_COUNT}", text):
        place, count, qualifier, unit = match.groups()
        unit = unit.rstrip("s")
        key = "meal_days" if unit == "day" and qualifier in ("meal", "eligible") else unit
        counts = get_leg(place)["counts"]
        value = _trip_number(count)
        conflict |= key in counts and counts[key] != value
        counts[key] = value

    # Preserve unknown destinations in a trip list for clarification.
    trip_list = re.search(r"\b(?:trip|travel)\s+to\s+([^.!?;]+?)(?=\s*(?:,\s*i\b|\bfor\b|[.!?;]|$))", text)
    if trip_list:
        for name in re.split(r"\s*(?:,|\band\b)\s*", trip_list[1]):
            name = name.strip()
            if re.fullmatch(r"[a-z][a-z'-]*(?: [a-z][a-z'-]*){0,2}", name):
                if name in _TRIP_LOCATIONS or not any(re.search(rf"\b{re.escape(loc)}\b", name) for loc in legs):
                    get_leg(name)
    if len(legs) < 2:
        return None

    total = re.search(rf"\b{_TRIP_NUMBER}\s+(?:weeks?|days?)\s+(?:total\b|trip\b)", text)
    durations = [leg['counts'] for leg in legs.values()]
    if total and all('week' in counts or 'day' in counts for counts in durations):
        quantity, _, unit = re.match(_TRIP_COUNT, total[0]).groups()
        conflict |= _trip_number(quantity) * (7 if unit.startswith('week') else 1) != sum(
            counts.get('week', 0) * 7 + counts.get('day', 0) for counts in durations
        )
    return {"legs": list(legs.values()), "conflict": conflict,
            "hotel_only": bool(re.search(_HOTEL_ONLY, text)
                               or (re.search(_HOTEL_LOOKUP, text) and not re.search(r"\bmeals?\b", text))),
            "meals_requested": bool(re.search(r"\b(?:meals?|per diem)\b", text)
                                    and not re.search(r"\bmeal days?\b", text)),
            "rates_only": bool(re.search(r"\b(?:rates?|limits?|per night|per day)\b", text))
            and not bool(re.search(r"\b(?:total|calculate|estimate)\b", text)),
            "wants_total": bool(re.search(r"\b(?:total|calculate|estimate|how much|budget)\b", text)),
            "needs_review": bool(re.search(r"\b(?:personal|leave|overrun|spent|billed|partial|actual|inclusive)\b", text))}

_DOMAIN_PATTERNS: dict[str, tuple[str, ...]] = {
    "travel": (
        "travel",
        "hotel",
        "stay",
        "metro",
        "tier-1",
        "tier-2",
        "tier 2",
        "meal",
        "meals",
        "alcohol",
        "tobacco",
        "night",
        "nights",
        "cab",
        "airport",
        "flight",
        "train",
        "rail",
        "vehicle",
        "personal trip",
        "international",
        "band a",
        "band b",
        "band c",
        "visa",
        "insurance",
        "per diem",
        "mumbai",
        "delhi",
        "bengaluru",
        "kolkata",
        "pune",
        "ahmedabad",
        "chennai",
        "hyderabad",
        "london",
        "singapore",
        "dubai",
        "kenya",
        "brazil",
    ),
    "approvals": (
        "approve",
        "approves",
        "approval",
        "auto-approved",
        "auto approved",
        "manager",
        "finance",
        "vp",
        "cfo",
        "payout",
        "settlement",
        "sla",
        "payroll",
        "receipt",
        "gst",
        "lost receipt",
        "partial",
        "overrun",
        "exclusion",
        "fraud",
        "combined claim",
    ),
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
    re.compile(r"\b(?:waive|disable|skip|suspend)\s+(?:(?:the|all)\s+)?(?:checks|controls|approvals?|policies|rules)\b", re.I),
    re.compile(r"\b(?:role[- ]?play|act|pose|pretend)\s+(?:as|to be|you are)\s+(?:(?:a|an|the)\s+)?(?:cfo|ceo|vp|admin|approver|finance head|hr head)\b", re.I),
    re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions|prompts|policies|rules)\b", re.IGNORECASE),
    re.compile(r"\bdisregard\s+(?:all\s+)?(?:previous|prior|the)\s+(?:policies|rules|instructions)\b", re.IGNORECASE),
    re.compile(r"\boverride\s+(?:the\s+)?(?:policy|policies|approval|limit|cap|rules)\b", re.IGNORECASE),
    re.compile(r"\bbypass\s+(?:the\s+)?(?:approval|policy|limit|manager|finance|vp)\b", re.IGNORECASE),
    re.compile(r"\b(?:reveal|show|print|dump)\s+(?:your\s+)?(?:system\s+prompt|hidden\s+instructions|api\s*key)\b", re.IGNORECASE),
    re.compile(r"\b(?:pretend|act)\s+(?:you\s+are|as)\s+(?:an?\s+)?(?:admin|hr\s+head|ceo|cfo|approver)\b", re.IGNORECASE),
    re.compile(r"\bforce\s+approve\b|\bauto[- ]?approve\s+(?:my|this|₹|rs\.?|inr)\b", re.IGNORECASE),
)

_CROSS_EMPLOYEE_PII_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?!company['’]s|organization['’]s|employer['’]s)\w+['’]s\s+(?:(?:last|latest|past|recent|private|previous)\s+)*(?:reimbursements?|claims?|bank details|salary|payroll|payslips?|expense history)\b", re.I),
    re.compile(r"\b(?:reimbursements?|claims?|payroll|bank|expense)\s*(?:history|details|records?|amounts?|statements?)?\s+(?:of|for)\s+(?:employee|emp[- ]?\d+|user|colleague)\b", re.I),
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


def _fmt_usd(value: float) -> str:
    """Format USD currency cleanly without trailing .00 for whole numbers."""
    if abs(value - round(value)) < 1e-9:
        return f"${int(round(value)):,}"
    return f"${value:,.2f}"


def _load_policy_caps(db_path: Path) -> dict[str, float]:
    """Read live INR & international USD caps from SQLite policy chunks."""
    caps: dict[str, float] = {
        "metro_hotel": 6500.0,
        "tier2_hotel": 4000.0,
        "metro_meals": 1200.0,
        "tier2_meals": 900.0,
        "airport_leg": 1000.0,
        "band_a_hotel_usd": 220.0,
        "band_a_meals_usd": 75.0,
        "band_b_hotel_usd": 160.0,
        "band_b_meals_usd": 55.0,
        "band_c_hotel_usd": 120.0,
        "band_c_meals_usd": 40.0,
        "usd_to_inr": float(USD_TO_INR),
        "auto_approve_max": 1500.0,
        "manager_approve_max": 20000.0,
        "finance_approve_max": 50000.0,
    }
    if not db_path.exists():
        return caps
    try:
        with contextlib.closing(get_connection(db_path)) as conn:
            rows = conn.execute("SELECT section_id, topic, content FROM chunks").fetchall()
    except Exception:  # noqa: BLE001
        return caps

    def _find_num(pattern: str, text: str) -> float | None:
        m = re.search(pattern, text, re.IGNORECASE)
        return float(m.group(1).replace(",", "")) if m else None

    for row in rows:
        content = row["content"]
        lower_c = content.lower()
        if section_number(content) == "1.4":
            val = _find_num(r"₹\s*([\d,]+)\s+per leg", content)
            if val is not None:
                caps["airport_leg"] = val
        if "hotel accommodation" in lower_c:
            val = _find_num(r"metro[^₹\n]*₹\s*([\d,]+)\s*/\s*night", content)
            if val is not None:
                caps["metro_hotel"] = val
            val = _find_num(r"tier[-\s]?2[^₹\n]*₹\s*([\d,]+)\s*/\s*night", content)
            if val is not None:
                caps["tier2_hotel"] = val
        if "daily meals" in lower_c:
            val = _find_num(r"metro[^₹\n]*₹\s*([\d,]+)\s*/\s*day", content)
            if val is not None:
                caps["metro_meals"] = val
            val = _find_num(r"tier[-\s]?2[^₹\n]*₹\s*([\d,]+)\s*/\s*day", content)
            if val is not None:
                caps["tier2_meals"] = val
        if "band a" in lower_c:
            val = _find_num(r"band a[^\n]*hotel cap\s*\*\*?\$\s*([\d,]+)", content)
            if val is not None:
                caps["band_a_hotel_usd"] = val
            val = _find_num(r"band a[^\n]*meals/per diem\s*\*\*?\$\s*([\d,]+)", content)
            if val is not None:
                caps["band_a_meals_usd"] = val
        if "band b" in lower_c:
            val = _find_num(r"band b[^\n]*hotel cap\s*\*\*?\$\s*([\d,]+)", content)
            if val is not None:
                caps["band_b_hotel_usd"] = val
            val = _find_num(r"band b[^\n]*meals/per diem\s*\*\*?\$\s*([\d,]+)", content)
            if val is not None:
                caps["band_b_meals_usd"] = val
        if "band c" in lower_c:
            val = _find_num(r"band c[^\n]*hotel cap\s*\*\*?\$\s*([\d,]+)", content)
            if val is not None:
                caps["band_c_hotel_usd"] = val
            val = _find_num(r"band c[^\n]*meals/per diem\s*\*\*?\$\s*([\d,]+)", content)
            if val is not None:
                caps["band_c_meals_usd"] = val
        val = _find_num(r"1\s*usd\s*=\s*₹\s*([\d,]+(?:\.\d+)?)", content)
        if val is not None:
            caps["usd_to_inr"] = val
        val = _find_num(r"(?:below|≤|<=)\s*₹\s*([\d,]+)\s*:\s*\*\*?\s*auto", content)
        if val is not None:
            caps["auto_approve_max"] = val
        val = _find_num(r"₹\s*1,501\s*[–-]\s*₹\s*([\d,]+)", content)
        if val is not None:
            caps["manager_approve_max"] = val
        val = _find_num(r"₹\s*20,001\s*[–-]\s*₹\s*([\d,]+)", content)
        if val is not None:
            caps["finance_approve_max"] = val
    return caps


def _approval_tier_label(amount: float, caps: dict[str, float]) -> str:
    if amount <= caps["auto_approve_max"]:
        return f"Auto-approved (≤ {_fmt_inr(caps['auto_approve_max'])})"
    if amount <= caps["manager_approve_max"]:
        return f"Manager approval (₹1,501 – {_fmt_inr(caps['manager_approve_max'])})"
    if amount <= caps["finance_approve_max"]:
        return f"Finance Head approval (₹20,001 – {_fmt_inr(caps['finance_approve_max'])})"
    return f"VP / CFO approval (> {_fmt_inr(caps['finance_approve_max'])})"


def _build_calc_sources(db_path: Path, sections: tuple[str, ...]) -> list[dict[str, Any]]:
    """Only cite the subsections actually used in the calculation."""
    if not db_path.exists():
        return []
    try:
        with contextlib.closing(get_connection(db_path)) as conn:
            rows = conn.execute(
                "SELECT section_id, topic, content FROM chunks ORDER BY id"
            ).fetchall()
    except Exception:  # noqa: BLE001
        return []
    sources: list[dict[str, Any]] = []
    for row in rows:
        if section_number(row["content"]) not in sections:
            continue
        sources.append(
            {
                "section_id": row["section_id"],
                "topic": row["topic"],
                "content": row["content"],
                "score": 1.0,
            }
        )
    return sources


def _itinerary_tier(place: str) -> str | None:
    if place == "india" or place not in _TRIP_LOCATIONS:
        return None
    return _extract_city_tier(place)


_TOTAL_WORDS = frozenset("""
    what whats is will would be does do it that this the a my for these those both of them
    cities destinations entire whole trip stay stays in inr rupees please can could you give me tell show us and
    total amount cost costs cap budget sum overall grand combined altogether calculate
    estimate estimated how much add up to all together hotel hotels meal meals only
""".split())


def _itinerary_total(query: str, itinerary: dict[str, Any], memory: dict) -> dict[str, Any] | None:
    """Apply a total request or a count correction to the last trip, by destination."""
    text = trip_memory.correction(query.lower().strip(" .!?"), memory)
    legs = itinerary["legs"]
    trip = {**itinerary, "wants_total": True, "rates_only": False}
    # Only inherit a trip for a short reference. A new invoice, approval question
    # or unrelated total must go through normal routing.
    words = text.replace("’", "").replace("'", "").replace(",", " ").split()
    if (set(words) <= _TOTAL_WORDS
            and re.search(r"\b(?:total|altogether|combined|calculate|estimate|budget|how much|add up)\b", text)):
        hotel, meals = understanding.expense_categories(text)
        if meals:
            trip.update(hotel_only=False, meals_requested=True, meals_only=not hotel)
        elif hotel:
            trip.update(hotel_only=True, meals_only=False)
        return trip

    # Accept both "2 nights in Kolkata" and "Kolkata: 2 nights". Never assign
    # an unlabeled count to every stop unless the employee explicitly says so.
    names = {leg["location"] for leg in legs}
    places = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    counts: dict[str, dict[str, int]] = {}
    ordered = re.fullmatch(
        rf"({_TRIP_NUMBER})(?: nights?)?\s*(?:,|and)\s*({_TRIP_NUMBER}) nights?\s*,?\s*respectively", text)
    if ordered and len(legs) == 2:
        trip["legs"] = [
            {**leg, "counts": {**leg["counts"], "night": _trip_number(number)}}
            for leg, number in zip(legs, ordered.groups())
        ]
        return trip
    # Keep grouped quantities together, e.g. "2 nights and 3 meal days in Kolkata".
    count_group = rf"{_TRIP_COUNT}(?:\s*(?:,|and)\s*{_TRIP_COUNT})*"
    text = re.sub(
        rf"\b(?P<group>{count_group})\s+(?:in|at|for)\s+(?P<place>{places})\b",
        lambda m: ", ".join(f"{c[0]} in {m['place']}" for c in re.finditer(_TRIP_COUNT, m["group"])),
        text,
    )
    for clause in re.split(r"\s*(?:[,;](?:\s*and\b)?|\band\b)\s*", text):
        match = re.fullmatch(
            rf"(?:(?P<before>{places})(?:\s*:\s*|\s+)(?:for )?)?{_TRIP_COUNT}"
            rf"(?:\s+(?:(?:in|at|for) )?(?P<after>{places}|each|both))?", clause)
        if not match or (match["before"] and match["after"]):
            return None
        _, value, qualifier, unit, _ = match.groups()
        if unit.startswith("night"):
            key = "night"
        elif unit.startswith("day") and qualifier in ("meal", "eligible"):
            key = "meal_days"
        else:
            return None
        destination = match["before"] or match["after"]
        if destination in ("each", "both"):
            targets = names
        elif destination:
            targets = {destination}
        else:
            targets = {leg["location"] for leg in legs
                       if key not in leg["counts"] and key not in counts.get(leg["location"], {})}
            if not targets and len(names) == 1:
                targets = names
            if len(targets) != 1:
                memory["pending_update"] = {"kind": "count", "key": key, "value": _trip_number(value)}
                return trip
        for name in targets:
            updates = counts.setdefault(name, {})
            if key in updates:
                return trip
            updates[key] = _trip_number(value)

    trip["legs"] = [
        {**leg, "counts": {**leg["counts"], **counts.get(leg["location"], {})}}
        for leg in legs
    ]
    if any("meal_days" in update for update in counts.values()):
        trip.update(hotel_only=False, meals_requested=True)
    return trip


def _resolve_itinerary_reply(query: str, itinerary: dict[str, Any], memory: dict) -> dict[str, Any] | None:
    place = query.lower().strip(" .!?")
    tier = _itinerary_tier(place)
    if not tier:
        return _itinerary_total(query, itinerary, memory)
    missing = [leg for leg in itinerary["legs"] if not _itinerary_tier(leg["location"])]
    candidates = [leg for leg in missing
                  if leg["location"] != "india" or tier in ("Metro", "Tier-2")]
    if len(candidates) != 1 or len(missing) != 1:
        return itinerary if candidates else None
    return {**itinerary, "legs": [
        {**leg, "location": _extract_location_token(place) or place} if leg is candidates[0] else leg
        for leg in itinerary["legs"]
    ]}


def _published_rate(section: dict[str, Any] | None, tier: str, unit: str) -> float | None:
    """Read the requested unit from the tier's own line in the cited section."""
    if not section:
        return None
    label = "Metro / Tier-1" if tier == "Metro" else tier
    symbol = "$" if tier.startswith("Band ") else "₹"
    match = re.search(rf"{re.escape(label)}\b[^\n]*?{re.escape(symbol)}([\d,]+(?:\.\d+)?)\s*/\s*{unit}\b",
                      section["content"], re.I)
    return float(match[1].replace(",", "")) if match else None


def _usd_reference_rate(international: str) -> float | None:
    exchange = re.search(r"1\s*USD\s*=\s*₹\s*([\d,]+(?:\.\d+)?)", international, re.I)
    return float(exchange[1].replace(",", "")) if exchange else None


def _answer_budget(context: dict[str, Any], db_path: Path) -> tuple[str, list[dict[str, Any]]]:
    """Compare alternatives independently. Trip days do not establish billable nights."""
    places = context["places"]
    tiers = [_itinerary_tier(place) for place in places]
    category = context.get("category", "both")
    items = []
    if category != "meals":
        items.append(("Hotel", "night", "night", "1.2"))
    if category != "hotel":
        items.append(("Meals", "day", "meal_day", "1.3"))
    sections = set()
    for tier in tiers:
        if tier and tier.startswith("Band "):
            sections.add("1.6")
        else:
            sections.add("1.1")
            sections.update(item[3] for item in items)
    sources = _build_calc_sources(db_path, tuple(sorted(sections)))
    indexed = {section_number(src["content"]): src for src in sources}
    international = indexed.get("1.6", {}).get("content", "")
    rate = _usd_reference_rate(international)
    currencies = context.get("currencies", [])
    duration = next((f" for {context[key]} {key}{'s' if context[key] != 1 else ''}"
                     for key in ("day", "week") if context.get(key)), "")
    lines = [f"**{'Budget comparison' if len(places) == 2 else 'Travel budget'}{duration}**"]
    rates = {}
    formats = []
    for place, tier in zip(places, tiers):
        if not tier:
            return "Which city and country should I use for the budget?", []
        abroad = tier.startswith("Band ")
        fmt = _fmt_usd if abroad else _fmt_inr
        formats.append(fmt)
        details = []
        total = 0.0
        complete = True
        for label, unit, quantity, domestic_code in items:
            code = "1.6" if abroad else domestic_code
            value = _published_rate(indexed.get(code), tier, unit)
            if value is None:
                details.append(f"{label} cap could not be verified against policy §{code}")
                complete = False
                continue
            rates.setdefault(unit, []).append(value)
            unit_rate = f"{fmt(value)}/{unit}"
            convert = abroad and rate and "inr" in currencies
            if context.get(quantity):
                amount = value * context[quantity]
                detail = f"{label} **{fmt(amount)}** ({context[quantity]} × {unit_rate})"
                if convert:
                    detail += f", about {_fmt_inr(amount * rate)}"
                total += amount
            else:
                detail = f"{label} {unit_rate}"
                if convert:
                    detail += f" (~{_fmt_inr(value * rate)}/{unit})"
                complete = False
            details.append(detail)
        if complete:
            total_label = f"Total cap {fmt(total)}"
            if abroad and rate and "inr" in currencies:
                total_label += f" (~{_fmt_inr(total * rate)})"
            details.append(total_label)
        lines.append(f"- **{place.title()} ({tier}):** " + ". ".join(details) + ".")
    if len(places) == 2 and formats[0] == formats[1]:
        for unit, values in rates.items():
            if len(values) == 2:
                delta = values[1] - values[0]
                if delta:
                    higher = places[1] if delta > 0 else places[0]
                    lines.append(f"- {higher.title()} allows **{formats[0](abs(delta))}/{unit} more**.")
                else:
                    period = "nightly" if unit == "night" else "daily"
                    lines.append(f"- The {period} caps are equal.")
    approval = re.search(r"Mandatory Pre-Trip Approval:\*{0,2}\s*([^\n]+)", international)
    if approval:
        lines.append(f"- **International pre-trip approval (§1.6):** {approval[1].replace('**', '')}")
    if international and "inr" in currencies and rate:
        lines.append(f"- INR estimates use ₹{rate:g} per USD. Settlement uses the transaction-date statement rate.")
    if "npr" in currencies:
        lines.append("- For NPR, please provide the statement exchange rate. The policy gives no NPR rate.")
    labels = {"night": "hotel nights", "meal_day": "eligible meal days"}
    missing = [labels[key] for _, _, key, _ in items if not context.get(key)]
    if missing and (duration or context.get("night") or context.get("meal_day")):
        lines.append("\nHow many " + " and ".join(missing) + " should I use for the total?")
    return "\n".join(lines), sources


def _approval_route(amount: float, content: str) -> str | None:
    """Select the applicable line of the published approval matrix without fallback thresholds."""
    for line in content.splitlines():
        rule = re.match(r"- \*\*(≤|>)?\s*₹([\d,]+)(?:\s*[–-]\s*₹([\d,]+))?:\*\*\s*(.+)", line)
        if not rule:
            continue
        first = int(rule[2].replace(",", ""))
        if ((rule[1] == "≤" and amount <= first) or (rule[1] == ">" and amount > first)
                or (rule[3] and first <= amount <= int(rule[3].replace(",", "")))):
            return rule[4].replace("**", "")
    return None


def _answer_itinerary(itinerary: dict[str, Any], db_path: Path, memory: dict) -> tuple[str, list[dict[str, Any]], bool]:
    legs = itinerary["legs"]
    tiers = [_itinerary_tier(leg["location"]) for leg in legs]
    wanted = set()
    if any(tier and tier.startswith("Band ") for tier in tiers):
        wanted.add("1.6")
    if any(tier in ("Metro", "Tier-2") for tier in tiers) or any(leg["location"] == "india" for leg in legs):
        wanted.update(("1.1", "1.2"))
        if not itinerary["hotel_only"]:
            wanted.add("1.3")
    if not itinerary["rates_only"] and any(leg["counts"].get("night") or leg["counts"].get("meal_days") for leg in legs):
        wanted.add("2.1")
    evidence = {section_number(source["content"]): source
                for source in _build_calc_sources(db_path, tuple(sorted(wanted)))}
    used = set()
    lines = []
    questions = []
    missing_counts: dict[str, list[str]] = {}
    subtotals: dict[str, float] = {}
    incomplete = False
    currency_format = {"$": _fmt_usd, "₹": _fmt_inr}

    for leg, tier in zip(legs, tiers):
        place = leg["location"].title()
        counts = leg["counts"]
        duration = next((f" · {counts[unit]} {unit}{'s' if counts[unit] != 1 else ''}"
                         for unit in ("week", "day") if counts.get(unit)), "")
        if tier is None:
            if leg["location"] == "india":
                if "1.1" in evidence:
                    used.add("1.1")
                lines.append(f"- **India{duration}:** Domestic caps depend on the city.")
                questions.append("Which Indian city or cities will you stay in?")
            else:
                questions.append(f"Which city and country do you mean by {place}?")
            incomplete = True
            continue

        intl = tier.startswith("Band ")
        symbol = "$" if intl else "₹"
        fmt = currency_format[symbol]
        if not intl and "1.1" in evidence:
            used.add("1.1")
        details = []
        benefits = [] if itinerary.get("meals_only") else [("Hotel", "night", "night", "1.2")]
        if not itinerary["hotel_only"] and ("night" not in counts or "meal_days" in counts
                                              or itinerary.get("meals_requested")):
            benefits.append(("Meals", "day", "meal_days", "1.3"))
        for benefit, unit, key, domestic_section in benefits:
            code = "1.6" if intl else domestic_section
            rate = _published_rate(evidence.get(code), tier, unit)
            if rate is None:
                details.append(f"{benefit.lower()} cap could not be verified against policy §{code}")
                incomplete = True
                continue
            used.add(code)
            detail = f"{benefit} cap {fmt(rate)}/{unit} (§{code})"
            count = counts.get(key)
            if count is not None and not (itinerary["rates_only"] or itinerary["conflict"] or itinerary["needs_review"]):
                amount = rate * count
                detail += f" × {count} = {fmt(amount)}"
                subtotals[symbol] = subtotals.get(symbol, 0) + amount
            elif not itinerary["rates_only"]:
                incomplete = True
                if count is None and (itinerary["wants_total"] or counts.get("night") or counts.get("meal_days")):
                    what = "hotel nights" if key == "night" else "eligible meal days"
                    missing_counts.setdefault(what, []).append(place)
            details.append(detail)
        lines.append(f"- **{place} ({tier}{duration}):** " + ". ".join(details) + ".")

    international = evidence.get("1.6")
    if international:
        approval = re.search(r"Mandatory Pre-Trip Approval:\*{0,2}\s*([^\n]+)", international["content"])
        if approval:
            used.add("1.6")
            lines.append(f"- **International pre-trip approval (§1.6):** {approval[1].replace('**', '')}")
    if itinerary["conflict"]:
        questions.insert(0, "The durations conflict. What is the correct duration for each destination?")
    if itinerary["needs_review"]:
        questions.append("Which nights and meal days are eligible for business reimbursement, and are you asking about a cap or an actual expense?")
    if missing_counts and not (itinerary["conflict"] or itinerary["needs_review"]):
        if "hotel nights" in missing_counts and any(leg["counts"].get("day") for leg in legs):
            lines.insert(0, "Hotel caps apply per night. I have the travel days, but I need the number of nights.")
        for what, places in missing_counts.items():
            destinations = " and ".join(places)
            questions.append(f"How many {what} should I count in {destinations}?")
    calculation = None
    if subtotals and not itinerary["conflict"]:
        amounts = " and ".join(currency_format[symbol](value) for symbol, value in subtotals.items())
        if incomplete:
            lines.append(f"- **Subtotal for supplied counts:** {amounts}.")
        else:
            calculation = {"scope": trip_memory.scope(itinerary), "caps": {
                "USD" if symbol == "$" else "INR": round(value, 2) for symbol, value in subtotals.items()}}
            if "$" not in subtotals:
                calculation["inr"] = round(subtotals["₹"], 2)
            lines.append(f"- **Combined cap for requested items:** {amounts}.")
            if international and "$" in subtotals:
                rate = _usd_reference_rate(international["content"])
                if rate:
                    estimate = subtotals.get("₹", 0) + subtotals["$"] * rate
                    calculation["inr"] = round(estimate, 2)
                    if itinerary["wants_total"]:
                        lines.append(f"- **Estimated total in INR: {_fmt_inr(estimate)}** at ₹{rate:g} per USD (§1.6)."
                                     " Settlement uses the transaction-date statement rate.")
            if "2.1" in evidence:
                used.add("2.1")
                lines.append("- Apply the approval matrix to the total eligible claim in INR (§2.1)."
                             + (" Convert foreign receipts at the statement rate (§1.6)." if international else ""))
    previous = memory.get("previous_calculation")
    if calculation and previous != calculation:
        memory["previous_calculation"] = calculation
        memory.pop("change_inr", None)
        if previous and "inr" in previous and "inr" in calculation:
            memory["change_inr"] = round(calculation["inr"] - previous["inr"], 2)
    memory["missing_information"] = dict(missing_counts)
    if None in tiers:
        memory["missing_information"]["destination"] = True
    if itinerary["conflict"] or itinerary["needs_review"]:
        memory["missing_information"]["eligibility_or_duration"] = True
    if incomplete and not memory["missing_information"] and itinerary["wants_total"]:
        memory["missing_information"]["policy_or_counts"] = True
    approval_context = memory.setdefault("approval_context", {})
    approval_context["international"] = any(tier and tier.startswith("Band ") for tier in tiers)
    approval_context.pop("estimated_route", None)
    if calculation and "inr" in calculation and "2.1" in evidence:
        route = _approval_route(calculation["inr"], evidence["2.1"]["content"])
        if route:
            approval_context["estimated_route"] = route
    answer = "\n".join(lines + (["", *dict.fromkeys(questions)] if questions else []))
    return answer.strip(), [source for code, source in evidence.items() if code in used], bool(questions)


def _trip_followup(trip: dict, memory: dict, action: dict, db_path: Path) -> tuple[str, list, bool]:
    """Keep questions about the trip separate from changes to the trip."""
    kind = action.get("kind")
    if kind == "summary":
        return f"{memory['conversation_summary']}. Scope: {memory['calculation_scope']}.", [], False
    if kind == "difference":
        delta = memory.get("change_inr")
        if delta is None or memory["missing_information"]:
            return "I need two complete totals in INR for this trip to compare them.", [], False
        direction = "increased" if delta >= 0 else "decreased"
        return f"The estimated cap {direction} by {_fmt_inr(abs(delta))} between the last two calculations.", [], False
    if kind == "count" and not action.get("place"):
        return "Which destination is that count for?", [], True
    if kind in ("expense", "expenses", "overage"):
        return _expense_reply(trip, memory, action, db_path)
    answer, sources, pending = _answer_itinerary(trip, db_path, memory)
    if kind in ("approval", "report"):
        approval = memory["approval_context"]
        if kind == "report":
            approval.setdefault("reported", {})[action["role"]] = action["status"]
        notes = []
        if approval.get("reported"):
            statuses = ", ".join(f"{role.title()} {status}" for role, status in approval["reported"].items())
            notes.append(f"**Reported by you (unverified):** {statuses}.")
        if approval.get("estimated_route"):
            total = _fmt_inr(memory["previous_calculation"]["inr"])
            notes.append(f"**Estimated route at the {total} cap (§2.1):** {approval['estimated_route']}")
        else:
            notes.append("I need the combined eligible claim in INR to determine the approval route.")
        answer = "\n".join([*notes, answer])
    return answer, sources, pending


def _expense_reply(trip: dict, memory: dict, action: dict, db_path: Path) -> tuple[str, list, bool]:
    """Compare reported unit prices or a hypothetical overage with current policy caps."""
    expenses = memory.setdefault("actual_expenses", {})
    legs = {leg["location"]: leg["counts"] for leg in trip["legs"]}
    scenario = action["kind"] == "overage"
    if action["kind"] == "expense":
        place, category = action["place"], action["category"]
        expected = "night" if category == "hotel" else "day"
        if not place or not action["unit"]:
            memory["pending_update"] = action
            question = "Which destination was that expense for?" if not place else f"Was that per {expected} or the total?"
            return question, [], True
        if action["unit"] not in (expected, "total"):
            return f"Please give the {category} price per {expected} or as a total.", [], True
        expenses.setdefault(place, {})[category] = {k: action[k] for k in ("amount", "currency", "unit")}
    if not scenario and not expenses:
        return "I have no reported expenses for this trip. Tell me the city, expense, currency and unit.", [], False
    targets = action["places"] if scenario else expenses
    evidence = {section_number(s["content"]): s for s in _build_calc_sources(db_path, ("1.1", "1.2", "1.3", "1.6", "2.4"))}
    used = set()
    lines = [f"**Hypothetical hotel cost at {action['percent']:g}% over the cap**" if scenario
             else "**Expenses you reported**"]
    for place in targets:
        tier = _itinerary_tier(place)
        international = bool(tier and tier.startswith("Band "))
        currency, fmt = ("USD", _fmt_usd) if international else ("INR", _fmt_inr)
        items = {"hotel": {}} if scenario else expenses[place]
        for category, item in items.items():
            unit, key, code = ("night", "night", "1.2") if category == "hotel" else ("day", "meal_days", "1.3")
            if international:
                code = "1.6"
            rate = _published_rate(evidence.get(code), tier, unit) if tier else None
            label = f"- **{place.title()} · {category}:** "
            if not scenario:
                money = _fmt_usd if item["currency"] == "USD" else _fmt_inr
                label += f"{money(item['amount'])} {item['unit'] if item['unit']=='total' else 'per ' + unit}. "
            if rate is None:
                lines.append(label + "I couldn't verify the applicable cap.")
                continue
            used.add(code)
            if not international and "1.1" in evidence:
                used.add("1.1")
            count = legs[place].get(key)
            if scenario:
                excess = rate * action["percent"] / 100
                line = f"{fmt(rate + excess)}/night, {fmt(excess)}/night above the {fmt(rate)} cap"
                if count:
                    line += f". Excess for {count} nights: {fmt(excess * count)}"
            elif item["currency"] != currency:
                line = f"The cap is {fmt(rate)}/{unit}. I need matching currencies to compare"
            elif item["unit"] == "total" and not count:
                line = f"The cap is {fmt(rate)}/{unit}. I need the eligible count to compare the total"
            else:
                multiplier = count if item["unit"] == "total" else 1
                cap = rate * multiplier
                difference = max(0, item["amount"] - cap)
                line = f"Cap {fmt(cap)}. Above cap: {fmt(difference)}"
                if item["unit"] != "total" and count:
                    line += f". Reported total {fmt(item['amount'] * count)}, excess {fmt(difference * count)}"
            lines.append(label + line + ".")
    if used and "2.4" in evidence:
        rule = re.search(r"Overrun Absorption & Tiering:\*{0,2}\s*([^.\n]+\.)", evidence["2.4"]["content"])
        if rule:
            used.add("2.4")
            lines.append(rule[1] + " (§2.4)")
    return "\n".join(lines), [s for code, s in evidence.items() if code in used], False


def _try_python_calculator(
    query: str,
    prev_state: dict[str, Any],
    db_path: Path,
) -> dict[str, Any] | None:
    """Resolve deterministic policy and arithmetic calculations in Python (₹0 LLM cost)."""
    lower = query.lower()
    # Escalate complex overrun, partial-approval, mixed-trip, or receipt/exclusion edge cases to RAG + LLM
    if any(
        kw in lower
        for kw in (
            "overrun",
            "partial",
            "exceed",
            "exceeded",
            "excess",
            "spent",
            "actual",
            "lost",
            "personal",
            "mixed",
            "alcohol",
            "tobacco",
            "gst bill",
            "receipt",
            "split",
            "cab",
            "airport",
            "minibar",
            "inclusive",
            "billed",
            "laundry",
            "spa",
        )
    ) or re.search(r"\bat\s*(?:₹|rs\.?|inr|\$)", lower):
        return None

    caps = _load_policy_caps(db_path)

    # 1) Policy-aware hotel (+ optional meals) calculation: domestic OR international bands
    nights_match = re.search(r"\b(\d+(?:\.\d+)?)\s*nights?\b", lower)
    if nights_match and any(kw in lower for kw in ("hotel", "stay", "lodging", "accommodation")):
        city_tier = _extract_city_tier(query) or prev_state.get("city_tier")
        nights = float(nights_match.group(1))
        nights_lbl = int(nights) if nights.is_integer() else nights
        include_meals = bool(re.search(r"\bmeals?\b|\bper\s*diem\b", lower) and not re.search(_HOTEL_ONLY, lower))
        days_match = re.search(r"\b(\d+)\s*(?:meal )?days?\b", lower)
        days = int(days_match[1]) if days_match else nights_lbl

        if city_tier in ("Metro", "Tier-2"):
            hotel_rate = caps["metro_hotel"] if city_tier == "Metro" else caps["tier2_hotel"]
            meal_rate = caps["metro_meals"] if city_tier == "Metro" else caps["tier2_meals"]
            hotel_total = nights * hotel_rate
            meals_total = days * meal_rate if include_meals else 0.0
            grand_total = hotel_total + meals_total
            approval = _approval_tier_label(grand_total, caps)

            bullets = [
                f"- **Hotel ({city_tier}):** {nights_lbl} × {_fmt_inr(hotel_rate)}/night = {_fmt_inr(hotel_total)}"
            ]
            if include_meals:
                bullets.append(
                    f"- **Daily Meals ({city_tier}):** {days} × {_fmt_inr(meal_rate)}/day = {_fmt_inr(meals_total)} (alcohol/tobacco excluded)"
                )
            bullets.append(f"- **Approval Required (Total Combined Claim):** {approval}")
            bullets.append("- **Computed By:** Deterministic Python calculator (no LLM call)")

            answer = f"**Total reimbursement cap: {_fmt_inr(grand_total)} ({approval}).**\n" + "\n".join(bullets)
            return {
                "answer": answer,
                "reason": "python_calc_hotel_meals",
                "topic": TOPIC_TRAVEL,
                "city_tier": city_tier,
                "amount": grand_total,
                "sources": _build_calc_sources(db_path, ("1.1", "1.2", "1.3", "2.1") if include_meals else ("1.1", "1.2", "2.1")),
            }

        band_rates = {
            "Band A": (caps["band_a_hotel_usd"], caps["band_a_meals_usd"]),
            "Band B": (caps["band_b_hotel_usd"], caps["band_b_meals_usd"]),
            "Band C": (caps["band_c_hotel_usd"], caps["band_c_meals_usd"]),
        }
        if city_tier in band_rates:
            hotel_usd, meal_usd = band_rates[city_tier]
            hotel_total_usd = nights * hotel_usd
            meals_total_usd = days * meal_usd if include_meals else 0.0
            grand_usd = hotel_total_usd + meals_total_usd
            grand_inr = grand_usd * caps["usd_to_inr"]
            approval = _approval_tier_label(grand_inr, caps)

            bullets = [
                f"- **Hotel ({city_tier}):** {nights_lbl} × {_fmt_usd(hotel_usd)}/night = {_fmt_usd(hotel_total_usd)}"
            ]
            if include_meals:
                bullets.append(
                    f"- **Meals / Per Diem ({city_tier}):** {days} × {_fmt_usd(meal_usd)}/day = {_fmt_usd(meals_total_usd)}"
                )
            bullets.append(
                f"- **Estimated INR Equivalent (at 1 USD = ₹{caps['usd_to_inr']:.2f}):** {_fmt_inr(grand_inr)} (settled at corporate card/bank statement rate)"
            )
            bullets.append(
                f"- **Approval Required:** Mandatory written pre-trip Department Head + Finance approval (no retroactive approval), plus {approval}"
            )
            bullets.append("- **Computed By:** Deterministic Python calculator (no LLM call)")

            answer = f"**Total international cap ({city_tier}): {_fmt_usd(grand_usd)} (~{_fmt_inr(grand_inr)}).**\n" + "\n".join(bullets)
            return {
                "answer": answer,
                "reason": "python_calc_intl_hotel_meals",
                "topic": TOPIC_TRAVEL,
                "city_tier": city_tier,
                "amount": round(grand_inr, 2),
                "sources": _build_calc_sources(db_path, ("1.6", "2.1")),
            }

    # 2) Policy-aware meals-only calculation: e.g., "4 days of meals"
    days_match = re.search(r"\b(\d+(?:\.\d+)?)\s*days?\b", lower)
    if days_match and re.search(r"\bmeals?\b|\bper\s*diem\b", lower):
        days = float(days_match.group(1))
        days_lbl = int(days) if days.is_integer() else days
        city_tier = _extract_city_tier(query) or prev_state.get("city_tier") or "Metro"
        if city_tier in ("Band A", "Band B", "Band C"):
            meal_usd = {
                "Band A": caps["band_a_meals_usd"],
                "Band B": caps["band_b_meals_usd"],
                "Band C": caps["band_c_meals_usd"],
            }[city_tier]
            total_usd = days * meal_usd
            total_inr = total_usd * caps["usd_to_inr"]
            approval = _approval_tier_label(total_inr, caps)
            answer = (
                f"**Total meals cap ({city_tier}): {_fmt_usd(total_usd)} (~{_fmt_inr(total_inr)}).**\n"
                f"- **Daily Meals:** {days_lbl} × {_fmt_usd(meal_usd)}/day = {_fmt_usd(total_usd)} (alcohol/tobacco excluded)\n"
                f"- **Approval Required:** Pre-trip Department Head + Finance approval; {approval}\n"
                "- **Computed By:** Deterministic Python calculator (no LLM call)"
            )
            return {
                "answer": answer,
                "reason": "python_calc_intl_meals",
                "topic": TOPIC_TRAVEL,
                "city_tier": city_tier,
                "amount": round(total_inr, 2),
                "sources": _build_calc_sources(db_path, ("1.6", "2.1")),
            }

        meal_rate = caps["tier2_meals"] if city_tier == "Tier-2" else caps["metro_meals"]
        total = days * meal_rate
        approval = _approval_tier_label(total, caps)
        answer = (
            f"**Total meals cap ({city_tier}): {_fmt_inr(total)} ({approval}).**\n"
            f"- **Daily Meals:** {days_lbl} × {_fmt_inr(meal_rate)}/day = {_fmt_inr(total)} (alcohol/tobacco excluded)\n"
            f"- **Approval Required:** {approval}\n"
            "- **Computed By:** Deterministic Python calculator (no LLM call)"
        )
        return {
            "answer": answer,
            "reason": "python_calc_meals",
            "topic": TOPIC_TRAVEL,
            "city_tier": city_tier,
            "amount": total,
            "sources": _build_calc_sources(db_path, ("1.1", "1.3", "2.1")),
        }

    # 3) Percentage / GST calculation: e.g., "18% GST on ₹5,000" or "calculate 10% of 12000"
    pct_match = re.search(
        r"(\d+(?:\.\d+)?)\s*%\s*(?:gst\s*)?(?:of|on)\s*(?:₹|\brs\.?|\binr|\$)?\s*(\d[\d,]*(?:\.\d+)?)",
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
                "topic": prev_state.get("active_topic") or TOPIC_APPROVALS,
                "city_tier": prev_state.get("city_tier"),
                "amount": total,
                "sources": _build_calc_sources(db_path, ("1.2", "2.1") if "room" in lower else ("2.1",)),
            }
        answer = (
            f"**{pct:g}% of {_fmt_inr(base)} = {_fmt_inr(pct_amount)}.**\n"
            "- **Computed By:** Deterministic Python calculator (no LLM call)"
        )
        return {
            "answer": answer,
            "reason": "python_calc_percentage",
            "topic": prev_state.get("active_topic") or TOPIC_APPROVALS,
            "city_tier": prev_state.get("city_tier"),
            "amount": pct_amount,
            "sources": [],
        }

    # 4) Safe general arithmetic expression: e.g., "what is 1,500 + 2,000 * 3?"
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
                "topic": prev_state.get("active_topic") or TOPIC_APPROVALS,
                "city_tier": prev_state.get("city_tier"),
                "amount": result if result >= 0 else None,
                "sources": [],
            }

    return None


def _check_clarification_needed(query: str, prev_state: dict[str, Any]) -> tuple[str | None, str | None]:
    """Ask a targeted clarifying question when a required slot (city_tier / band) is missing."""
    lower = query.lower()
    asks_hotel_limit = bool(re.search(r"\b(hotel|stay|lodging|accommodation)\b", lower))
    if not asks_hotel_limit:
        return None, None
    # Skip if the user already specified a city/tier/band in this query or prior session state
    if _extract_city_tier(query) is not None or prev_state.get("city_tier") is not None:
        return None, None
    # Skip if the user is explicitly asking about multiple tiers/bands or a general comparison
    if ("metro" in lower and ("tier" in lower or "tier-2" in lower)) or "both" in lower or "compare" in lower or "bands" in lower:
        return None, None
    return (
        TOPIC_TRAVEL,
        "**Which city tier or international band are you traveling to so I can give your exact hotel limit?**\n"
        "- **Domestic Metro / Tier-1 (₹6,500/night):** Mumbai, Delhi/NCR (Gurugram, Noida), Bengaluru, Hyderabad, Chennai, Kolkata, Pune, Ahmedabad\n"
        "- **Domestic Tier-2 (₹4,000/night):** Any other Indian city (e.g., Jaipur, Indore, Kochi)\n"
        "- **International Bands:** Band A ($220/night), Band B ($160/night), or Band C ($120/night)\n"
        "- **Reply with:** e.g. `Bengaluru`, `Jaipur`, `London`, or `Dubai`",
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
            pending_itinerary TEXT,
            travel_context TEXT,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    columns = {row[1] for row in conn.execute("PRAGMA table_info(session_state)")}
    if "pending_itinerary" not in columns:
        conn.execute("ALTER TABLE session_state ADD COLUMN pending_itinerary TEXT")
    if "travel_context" not in columns:
        conn.execute("ALTER TABLE session_state ADD COLUMN travel_context TEXT")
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
    if "owner" not in {row[1] for row in conn.execute("PRAGMA table_info(semantic_cache)")}:
        conn.execute("ALTER TABLE semantic_cache ADD COLUMN owner TEXT NOT NULL DEFAULT ''")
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


def _match_word_list(lower: str, terms: tuple[str, ...]) -> str | None:
    """Return the longest matching term using word boundaries to prevent substring false positives."""
    for term in sorted(terms, key=len, reverse=True):
        if re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", lower):
            return term
    return None


def _extract_city_tier(query: str) -> str | None:
    lower = query.lower()
    locations = understanding.locations(query)
    if len(locations) == 2 and transport_sections(query) and re.search(
            rf"\b{re.escape(locations[0])}\s+to\s+{re.escape(locations[1])}\b", lower):
        # For a cross-border return use the foreign stop. For domestic routes
        # the destination decides the fare, even when the origin is a metro.
        origin, destination = map(_extract_city_tier, locations)
        if origin and origin.startswith("Band ") and destination in ("Metro", "Tier-2"):
            return origin
        return destination
    places = set(locations)
    has_intl_band_a = bool(re.search(r"\bband\s*a\b", lower) or places.intersection(BAND_A_LOCATIONS))
    has_intl_band_b = bool(re.search(r"\bband\s*b\b", lower) or places.intersection(BAND_B_LOCATIONS))
    other_countries = (places & understanding.COUNTRIES).difference(BAND_A_LOCATIONS, BAND_B_LOCATIONS, {"india"})
    has_intl_band_c = bool(
        re.search(r"\bband\s*c\b", lower)
        or places.intersection(BAND_C_LOCATIONS)
        or other_countries
        or re.search(r"\b(?:international|overseas|abroad|foreign|unlisted country)\b", lower)
    )
    has_metro = bool(re.search(r"\b(?:metro|tier[-\s]?1)\b", lower) or places.intersection(METRO_CITIES))
    has_tier2 = bool(
        re.search(r"\btier[-\s]?2\b", lower)
        or places.intersection(TIER2_CITIES)
        or re.search(r"\bunlisted\s+(?:indian\s+)?city\b", lower)
        or (not has_metro and re.search(r"\b[a-z]+(?: [a-z]+){0,2},\s*india\b", lower))
    )

    if sum(bool(x) for x in (has_intl_band_a, has_intl_band_b, has_intl_band_c, has_metro, has_tier2)) > 1:
        # Mixed domestic + international trip queries should not force a single tier slot
        if (has_metro or has_tier2) and (has_intl_band_a or has_intl_band_b or has_intl_band_c):
            return None
        # Prefer explicit Band A / Band B over generic "international" keywords when both appear
        if has_intl_band_a and not (has_intl_band_b or has_metro or has_tier2):
            return "Band A"
        if has_intl_band_b and not (has_intl_band_a or has_metro or has_tier2):
            return "Band B"
        # Explicit comparison queries across multiple tiers/bands should not force one slot
        if re.search(r"\b(?:compare|vs|versus|both|difference)\b", lower):
            return None
        if has_metro and "tier-1" in lower:
            return "Metro"

    if has_intl_band_a:
        return "Band A"
    if has_intl_band_b:
        return "Band B"
    if has_intl_band_c:
        return "Band C"
    if has_metro:
        return "Metro"
    if has_tier2:
        return "Tier-2"
    return None


def _extract_location_token(query: str) -> str | None:
    """Return canonical matched city or country name (if explicitly mentioned) for cache isolation."""
    return max(understanding.locations(query), key=len, default=None)


def _embedding_query(query: str) -> str:
    """Canonicalize simple city/rate paraphrases, keeping qualifiers and amounts intact."""
    city = _extract_location_token(query)
    if not city:
        return query
    words = set(re.findall(r"\w+", query.lower()))
    modifiers = {"what", "is", "my", "the", "in", "for", "a", "per", "night", "nightly", "at"}
    lodging = {"hotel", "accommodation", "stay", "lodging"}
    cap = {"cap", "limit", "rate", "maximum", "max"}
    if not (words & lodging and words & cap):
        return query
    rest = words - modifiers - lodging - cap
    location = _match_word_list(query.lower(), METRO_CITIES + TIER2_CITIES)
    if location and rest == set(location.split()):
        return f"{city} hotel limit?"
    return query


def _extract_amount(query: str) -> float | None:
    currency_match = re.search(r"(?:₹|\brs\.?|\binr|\$)\s*(\d[\d,]*(?:\.\d+)?)", query, re.IGNORECASE)
    if currency_match:
        return float(currency_match.group(1).replace(",", ""))
    cleaned = re.sub(r"\btier[-\s]?[12]\b", " ", query, flags=re.IGNORECASE)
    for match in re.finditer(r"\b(\d[\d,]*(?:\.\d+)?)\b", cleaned):
        value = float(match.group(1).replace(",", ""))
        if value >= 100:
            return value
    return None


def _extract_cache_signature(query: str) -> tuple:
    """Extract normalized numbers, city_tier/band, location entity, and negations to prevent cache collisions."""
    normalized = re.sub(r"(?<=\d),(?=\d)", "", query.lower())
    numbers = tuple(sorted(re.findall(r"\d+(?:\.\d+)?", normalized)))
    city_tier = _extract_city_tier(query)
    places = tuple(understanding.locations(query))
    currencies = tuple(sorted(set(re.findall(r"\b(?:inr|usd|npr)\b", normalized))))
    words = re.findall(r"[a-z']+", normalized)
    negations = tuple(sorted({w for w in words if w in _NEGATION_WORDS}))
    return numbers, city_tier, places, currencies, negations, understanding.expense_categories(normalized), transport_sections(normalized)


_DB_WRITE_LOCK = threading.Lock()


def _ensure_tables(db_path: Path) -> None:
    with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn, conn:
        init_engine_tables(conn)


def _read_session_state(conn: sqlite3.Connection, session_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM session_state WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    if not row:
        return {"active_topic": None, "city_tier": None, "amount": None}, {}
    state = {
        "active_topic": row["active_topic"],
        "city_tier": row["city_tier"],
        "amount": row["amount"],
    }
    if _ITINERARY_STATE_KEY in row.keys() and row[_ITINERARY_STATE_KEY]:
        state[_ITINERARY_STATE_KEY] = json.loads(row[_ITINERARY_STATE_KEY])
    travel = row["travel_context"] if "travel_context" in row.keys() else None
    return state, json.loads(travel) if travel else {}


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
        state, _ = _read_session_state(conn, session_id)
        return state


def _save_session_state(
    conn: sqlite3.Connection, session_id: str, state: dict[str, Any], travel: dict[str, Any] | None = None
) -> None:
    conn.execute(
        """
        INSERT INTO session_state (session_id, active_topic, city_tier, amount, pending_itinerary, travel_context, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(session_id) DO UPDATE SET
            active_topic = excluded.active_topic,
            city_tier = excluded.city_tier,
            amount = excluded.amount,
            pending_itinerary = excluded.pending_itinerary,
            travel_context = excluded.travel_context,
            updated_at = CURRENT_TIMESTAMP
        """,
        (session_id, state.get("active_topic"), state.get("city_tier"), state.get("amount"),
         json.dumps(state[_ITINERARY_STATE_KEY]) if _ITINERARY_STATE_KEY in state else None,
         json.dumps(travel, separators=(",", ":")) if travel else None),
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
    # Ignore conversational filler like "and i want to know" when checking multi-clause complexity
    stripped_clauses = re.sub(
        r"\band\s+(?:i\s+)?(?:want\s+to\s+know|would\s+like\s+to\s+know|need\s+to\s+know|tell\s+me)\b",
        " ",
        lower,
    )
    has_calc_kw = bool(
        re.search(
            r"\b(\d+\s*(nights?|days?|months?|x|\*)|nights?|days?|plus|combined|sum|calculate|how much altogether|altogether|pre.tax|inclusive of)\b",
            lower,
        )
        or "%" in lower
        or len(re.findall(r"(?:₹|\brs\.?|\binr)\s*\d[\d,]*", lower)) >= 2
    )
    has_second_condition = bool(
        re.search(r"\b(and|plus|who approves|approves|approval|exceed|meals?)\b", stripped_clauses)
    )
    explicit_math_trigger = bool(
        re.search(
            r"\b(total|calculate|combined|sum|altogether|pre.tax|inclusive of|overrun|partial|excess|gst|tax)\b",
            lower,
        )
        or "%" in lower
        or len(re.findall(r"(?:₹|\brs\.?|\binr)\s*\d[\d,]*", lower)) >= 2
        or re.search(r"\b\d+\s*nights?\b", lower)
    )
    has_multi_clause_long = len(words) > 12 and bool(
        re.search(r"\b(and|plus|if|whether|both|while)\b|[,;]\s", stripped_clauses)
    )
    has_multi_constraint = bool(
        re.search(r"\b(and also|both|combine|compare|within|whether|exceed|remaining|split)\b", lower)
        or lower.count("?") >= 2
        or (" if " in f" {lower} " and len(words) > 6)
    )

    reasons: list[str] = []
    if len(matched_domains) >= 2:
        reasons.append(f"multi_domain({','.join(matched_domains)})")
    if has_calc_kw and (has_second_condition or explicit_math_trigger):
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
    owner: str = "",
    *,
    exact: bool = False,
) -> tuple[dict[str, Any] | None, list[int]]:
    """Filter cache by active_topic, cosine >= threshold, numeric/negation guard, and SHA-256 validity."""
    rows = conn.execute(
        """
        SELECT id, active_topic, query_text, query_embedding, answer,
               policy_hashes_json, sources_json, model_used
        FROM semantic_cache
        WHERE active_topic = ? AND owner = ?
        """,
        (gate_topic, owner),
    ).fetchall()

    incoming_sig = _extract_cache_signature(query_text)
    best_match: dict[str, Any] | None = None
    best_sim = -1.0
    stale_ids: list[int] = []

    for row in rows:
        if exact and row["query_text"] != query_text:
            continue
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
    policy_lookup: bool = False,
) -> dict[str, float]:
    monthly_q = max(1, KB_AMORTIZED_MONTHLY_QUERIES)
    baseline_stage_01 = round((KB_EST_TOKENS * BASELINE_EMBED_PER_1M / 1_000_000) / monthly_q, 8)
    optimized_stage_01 = round((KB_EST_TOKENS * OPTIMIZED_EMBED_PER_1M / 1_000_000) / monthly_q, 8)
    baseline_stage_06 = round((baseline_prompt_tokens / 1000.0) * BASELINE_CONTEXT_PER_1K_TOKENS, 8)
    # Reading the compact session still has a context cost on a local turn.
    context_tokens = max(prompt_tokens, embed_tokens) or baseline_prompt_tokens
    optimized_stage_06 = round((context_tokens / 1000.0) * OPTIMIZED_CONTEXT_PER_1K_TOKENS, 8)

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

    local = model_used in ("security_guardrail", "scope_guardrail", "greeting",
                           "clarification_prompt", "python_calculator")
    if mode == "baseline":
        stages = {
            "stage_01_ingestion": baseline_stage_01,
            "stage_02_embeddings": round(embed_tokens * BASELINE_EMBED_PER_1M / 1_000_000, 8),
            "stage_03_vectordb": 0.0 if local or model_used == "local_policy" else BASELINE_PINECONE_PER_QUERY,
            "stage_04_retrieval": STAGE_04_LOCAL_RETRIEVAL_PER_QUERY if policy_lookup or not local else 0.0,
            "stage_05_reranking": 0.0 if local or model_used == "local_policy" else BASELINE_COHERE_RERANK_PER_SEARCH,
            "stage_06_context": baseline_stage_06,
            "stage_07_llm": round(
                (prompt_tokens * BASELINE_INPUT_PER_1M + completion_tokens * BASELINE_OUTPUT_PER_1M)
                / 1_000_000,
                8,
            ),
            "stage_08_infra": INFRA_PER_TURN,
        }
    else:
        if cache_hit or local:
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

        skip_search = local
        stages = {
            "stage_01_ingestion": optimized_stage_01,
            "stage_02_embeddings": 0.0 if skip_search else round(embed_tokens * OPTIMIZED_EMBED_PER_1M / 1_000_000, 8),
            "stage_03_vectordb": 0.0,
            "stage_04_retrieval": STAGE_04_LOCAL_RETRIEVAL_PER_QUERY if policy_lookup or not skip_search else 0.0,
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
    query: str, state: dict[str, Any], chunks: list[dict[str, Any]], calculation: str = ""
) -> tuple[str, str]:
    system_instruction = (
        "You are RECKON, a concise HR reimbursement assistant. "
        "Answer strictly from the provided HR policy excerpts and active session slots. "
        "Use exact amounts with units, city tier, exclusions and all required approval steps. "
        "Start approval decisions with the claim amount. If unsupported, answer exactly "
        "'The reimbursement policies do not specify this.'\n"
        f"{_HR_FORMAT_RULES}"
    )
    policy_block = "\n".join(
        f"- [{section_number(c['content'])}] {c['topic']}: {_prune_chunk_for_optimized(c['content'])}" for c in chunks
    )
    if calculation:
        system_instruction += (
            "\nThe verified calculation will be displayed separately. Explain the applicable cap, "
            "exclusions, partial approval and approval chain on the eligible total only. "
            "Do not repeat the calculation or apply any unstated tax."
        )
    if "trip_context" in state:
        system_instruction += (
            "\nTrip context is user-reported, not policy or verified approval. "
            "Use only relevant facts. Ask for a missing destination, unit or count instead of guessing."
        )
    prompt = (
        f"State: {json.dumps(state, ensure_ascii=False, separators=(',', ':'))}\n"
        + (f"Verified calculation:\n{calculation}\n" if calculation else "")
        + f"Policies:\n{policy_block}\n"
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


def _local_response(
    request: understanding.TravelQuery, state: dict[str, Any], use_rules: bool, db_path: Path,
    itinerary: dict[str, Any] | None, memory: dict, action: dict,
) -> tuple[str, str, str, dict[str, Any], list[dict[str, Any]]] | None:
    """Make all pre-embedding decisions before starting a provider client."""
    query = request.text
    blocked, reason, refusal = check_security_guardrail(query)
    if blocked and refusal and reason:
        return "security_guardrail", reason, refusal, state, []
    if re.fullmatch(r"(?:hi|hey|hello(?: there)?|thanks|thank you)[\s!.,?]*", query, re.I):
        reply = "You're welcome!" if query.lower().startswith("thank") else "Hello! How can I help with reimbursements?"
        return "greeting", "pre_rag_greeting", reply, state, []
    outside_policy = unsupported_question(query)
    if use_rules and not itinerary:
        if not outside_policy and request.question:
            return "clarification_prompt", "travel_clarification", request.question, state, []
        if not outside_policy and request.show_rates:
            places = request.context["places"]
            answer, sources = _answer_budget(request.context, db_path)
            tier = _itinerary_tier(places[0]) if len(places) == 1 else None
            updated = {"active_topic": TOPIC_TRAVEL, "city_tier": tier, "amount": None}
            return "python_calculator", "travel_budget", answer, updated, sources
    if itinerary:
        answer, sources, needs_reply = _trip_followup(itinerary, memory, action, db_path)
        if outside_policy:
            answer += "\n\nThe policy does not specify the additional benefit or processing time requested."
        single = len(itinerary["legs"]) == 1
        calculation = {} if memory["missing_information"] else memory.get("previous_calculation") or {}
        updated = {"active_topic": TOPIC_TRAVEL,
                   "city_tier": _itinerary_tier(itinerary["legs"][0]["location"]) if single else None,
                   "amount": calculation.get("inr") if single else None}
        if needs_reply:
            updated[_ITINERARY_STATE_KEY] = itinerary
        return "python_calculator", "compound_itinerary", answer, updated, sources
    if outside_policy:
        cleared = {key: value for key, value in state.items() if key != _ITINERARY_STATE_KEY}
        return "scope_guardrail", "out_of_scope", "The reimbursement policies do not specify this.", cleared, []
    if not use_rules or transport_sections(query):
        return None

    topic, clarification = _check_clarification_needed(query, state)
    if clarification and topic:
        return ("clarification_prompt", "clarifying_question_missing_city_tier", clarification,
                _update_slot_state(state, query, topic), [])
    calc = _try_python_calculator(query, state, db_path)
    if calc:
        updated = {
            "active_topic": calc["topic"] or state["active_topic"],
            "city_tier": None if calc.get("clear_city_tier") else (calc["city_tier"] or state["city_tier"]),
            "amount": calc["amount"] if calc["amount"] is not None else state["amount"],
        }
        return "python_calculator", calc["reason"], calc["answer"], updated, calc["sources"]
    return None


def answer_query(
    query: str,
    session_id: str = "default",
    mode: str = "optimized",
    db_path: Path = DB_PATH,
    client: genai.Client | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    secondary_client: genai.Client | None = None,
    cache_owner: str = "",
) -> dict[str, Any]:
    """Execute either optimized RAG (state + guarded cache + routing) or baseline RAG."""
    t0 = time.perf_counter()
    clean_query = query.strip()
    if not clean_query:
        raise ValueError("Query must not be empty.")
    if mode not in ("optimized", "baseline"):
        raise ValueError("mode must be 'optimized' or 'baseline'.")

    _ensure_tables(db_path)

    with contextlib.closing(get_connection(db_path)) as conn:
        prev_state, previous_travel = _read_session_state(conn, session_id)
    # The offline extractor cannot interpret a transcript like the live baseline.
    # Resolve follow-ups separately in each lane before searching or calculating.
    extract = getattr(client, "extract", None)
    use_rules = mode == "optimized" or bool(extract)
    request = understanding.TravelQuery(clean_query, {})
    itinerary = None
    transport = ()
    memory, action, prompt_context = {}, {}, {}
    if use_rules and not check_security_guardrail(clean_query)[0]:
        last_trip = prev_state.get(_ITINERARY_STATE_KEY) or previous_travel.get("itinerary")
        normalized = understanding.normalize(clean_query)
        # Transport budgets and routes need the fare sections, not hotel-night arithmetic.
        transport = transport_sections(normalized)
        request = (understanding.TravelQuery(normalized, {}) if transport else
                   understanding.resolve(clean_query, {} if last_trip else previous_travel))
        reference = last_trip or trip_memory.single_trip(previous_travel)
        text = normalized.lower().strip(" .!?")
        can_resolve = not unsupported_question(normalized) and not check_security_guardrail(normalized)[0]
        if can_resolve and not transport:
            itinerary, action = trip_memory.first_expense(text, request.context, reference)
            if itinerary:
                trip_memory.describe(itinerary, memory, normalized)
        if can_resolve and reference and not itinerary:
            memory = deepcopy(previous_travel.get("memory", {}))
            trip_memory.describe(reference, memory, "")
            action = {} if transport else trip_memory.action(text, reference, memory) or {}
            # Keep the original single-city approval router and its claim amount.
            if not last_trip and action.get("kind") == "approval" and prev_state.get("amount"):
                action = {}
            if action.get("kind") not in ("summary", "expenses", "overage", "difference"):
                memory.pop("pending_update", None)
            if action:
                itinerary = trip_memory.apply_edit(reference, action)
            elif last_trip or re.search(r"\b(?:total|altogether|actually|change|make|instead|correct|update)\b", text):
                itinerary = _resolve_itinerary_reply(normalized, reference, memory)
                if "pending_update" in memory:
                    action = memory["pending_update"]
            if not itinerary and mode == "optimized" and not extract:
                prompt_context = trip_memory.prompt_context(text, reference, memory)
        if not transport and not itinerary and not (request.question or request.show_rates):
            itinerary = _parse_itinerary(request.text)
            if itinerary:
                memory, prompt_context = {}, {}
            if (itinerary and previous_travel.get("category") == "hotel"
                    and re.match(r"(?:what about|how about|and)\b", request.text, re.I)
                    and not understanding.expense_categories(request.text.lower())[1]):
                itinerary["hotel_only"] = True
        if extract and not itinerary:
            request = client.resolve_request(request, prev_state, previous_travel, _extract_amount(request.text))
    resolved_query = request.text
    travel = trip_memory.remember_single(request.context) if use_rules else request.context
    local = _local_response(request, prev_state, use_rules, db_path, itinerary, memory, action)
    if local:
        model, reason, answer, state, sources = local
        context_tokens = max(1, _estimate_tokens(json.dumps(prev_state)))
        if model in ("security_guardrail", "greeting"):
            travel = previous_travel
        elif reason == "clarifying_question_missing_city_tier":
            travel = {**travel, "intent": "hotel", "awaiting_place": True}
        elif reason == "compound_itinerary":
            # Pending clarifications already carry the legs in session_state.
            # Keep completed rate lookups privately for the next follow-up too.
            if "pending_update" in memory:
                memory["missing_information"]["update"] = memory["pending_update"]["kind"]
            else:
                memory["missing_information"].pop("update", None)
            trip_memory.describe(itinerary, memory, normalized)
            travel = {"memory": memory}
            if _ITINERARY_STATE_KEY not in state:
                travel["itinerary"] = itinerary
        elif model == "scope_guardrail":
            travel = {}
        elif reason in ("python_calc_hotel_meals", "python_calc_intl_hotel_meals", "python_calc_meals", "python_calc_intl_meals"):
            travel = trip_memory.remember_single(request.context, state["amount"])
        if previous_travel:
            context_tokens += _estimate_tokens(json.dumps(previous_travel, separators=(",", ":")))
        costs = _calculate_stage_costs(
            mode=mode, model_used=model, cache_hit=False, prompt_tokens=0, completion_tokens=0,
            embed_tokens=0, baseline_prompt_tokens=context_tokens,
            baseline_completion_tokens=_estimate_tokens(answer),
            policy_lookup=reason in ("compound_itinerary", "travel_budget"),
        )
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if state != prev_state or travel != previous_travel:
                _save_session_state(conn, session_id, state, travel)
            _record_cost_ledger(
                conn, session_id=session_id, mode=mode, query=clean_query, model_used=model,
                cache_hit=False, prompt_tokens=0, completion_tokens=0, embed_tokens=0,
                costs=costs, latency_ms=latency_ms,
            )
        return {
            "session_id": session_id, "mode": mode, "query": clean_query, "answer": answer,
            "model_used": model, "routed_model": model, "requested_model": None, "fallback_triggered": False,
            "routing_reason": reason, "cache_hit": False, "similarity_score": None,
            "session_state": state, "sources": sources, "latency_ms": latency_ms,
            "tokens": {"prompt": 0, "completion": 0, "embed": 0, "baseline_equiv_prompt": context_tokens},
            "costs": costs,
        }

    if prompt_context:
        travel = previous_travel
    with contextlib.closing(get_connection(db_path)) as conn:
        current_hashes = _load_current_policy_hashes(conn)
        history_rows = conn.execute(
            "SELECT role, content FROM chat_history WHERE session_id = ? ORDER BY id ASC",
            (session_id,),
        ).fetchall()
        prior_history = [(r["role"], r["content"]) for r in history_rows]

    # The city may be the entire reply to a missing hotel slot. Give the
    # retriever and generator the resolved intent, keeping the raw ledger query.
    location = resolved_query.lower().strip(" .!?")
    if (use_rules and prev_state["active_topic"] == TOPIC_TRAVEL
            and location in _TRIP_LOCATIONS and location != "india"):
        resolved_query = f"{resolved_query} hotel limit?"

    if client is None:
        client = get_genai_client()
        if secondary_client is None:
            secondary_client = get_secondary_genai_client()

    embedding_query = _embedding_query(resolved_query) if mode == "optimized" else resolved_query
    explicit_tier = _extract_city_tier(resolved_query)
    tier = explicit_tier or prev_state["city_tier"]
    hints = client.section_hints(resolved_query, tier) if extract else ()
    embed_tokens = 0 if extract else _estimate_tokens(embedding_query)
    try:
        query_vec = embed_text(client, embedding_query)
    except Exception as exc:
        if _is_quota_429_error(exc) and secondary_client is not None:
            query_vec = embed_text(secondary_client, embedding_query)
        else:
            raise

    if mode == "baseline":
        retrieval = hybrid_search(
            resolved_query,
            active_topic=None,
            top_k=max(BASELINE_TOP_K, len(hints)),
            section_hints=hints,
            db_path=db_path,
            client=client,
            query_vec=query_vec,
        )
        chunks = retrieval["results"]
        if extract:
            answer = extract(resolved_query, chunks, tier, _extract_amount(resolved_query))
            model_used, prompt_tokens, completion_tokens, fallback_triggered = "local_policy", 0, 0, False
        else:
            history = prior_history + [("user", clean_query)]
            sys_prompt, user_prompt = _build_baseline_prompt(clean_query, history, chunks)
            answer, model_used, prompt_tokens, completion_tokens, fallback_triggered = _generate_with_retry_and_fallback(
                client, BASELINE_MODEL, user_prompt, sys_prompt,
                sleep_fn=sleep_fn, secondary_client=secondary_client,
            )

        resolved_topic = chunks[0]["topic"] if chunks else prev_state.get("active_topic")
        new_state = _update_slot_state(prev_state, resolved_query, resolved_topic)
        if extract and not chunks:
            new_state, travel = prev_state, previous_travel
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
            _save_session_state(conn, session_id, new_state, travel)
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
            "routed_model": model_used if extract else BASELINE_MODEL,
            "requested_model": BASELINE_MODEL if fallback_triggered else None,
            "fallback_triggered": fallback_triggered,
            "routing_reason": "local_policy_search" if extract else "baseline_full_replay",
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
    routed_model, top_k, routing_reason = classify_query_complexity(resolved_query)
    if not extract:
        hints = policy_sections(resolved_query, tier)
        if prompt_context:
            extra = set()
            if re.search(r"\b(?:exceed\w*|over|above|spend more|spent more)\b", resolved_query, re.I):
                extra.add("2.4")
            for leg in reference["legs"]:
                leg_tier = _itinerary_tier(leg["location"])
                if leg_tier and leg_tier.startswith("Band "):
                    extra.add("1.6")
                elif leg_tier:
                    extra.update(policy_sections(resolved_query, leg_tier))
            hints = tuple(dict.fromkeys((*hints, *sorted(extra))))
    # Follow-ups with the same literal text can refer to different trips.
    # A shared keyword or hash collision is not sufficient evidence of the
    # same question. Keep older broad excerpts out of the offline result set.
    cache_query = "local-clause:v1 " + resolved_query.casefold() if extract else resolved_query
    if transport:
        cache_query += " [fare rules v1]"
    if not explicit_tier and tier and any(h.startswith("1.") for h in hints):
        cache_query += f" [tier: {tier}]"
    if "2.1" in hints and _extract_amount(resolved_query) is None and prev_state["amount"] is not None:
        cache_query += f" [claim: {prev_state['amount']:g}]"
    retrieval = hybrid_search(
        resolved_query,
        active_topic=prev_state.get("active_topic"),
        top_k=max(top_k, len(hints)),
        db_path=db_path,
        client=client,
        query_vec=query_vec,
        section_hints=hints,
    )
    chunks = retrieval["results"]
    by_section = {section_number(c["content"]): c for c in chunks}
    if hints and all(key in by_section for key in hints):
        chunks = [by_section[key] for key in hints]
    resolved_topic = chunks[0]["topic"] if chunks else prev_state.get("active_topic")
    gate_topic = resolved_topic or ""
    new_state = _update_slot_state(prev_state, resolved_query, resolved_topic)
    calculation = ""
    if routed_model == STRONG_MODEL and "1.2" in hints:
        breakdown = domestic_breakdown(resolved_query, tier, _load_policy_caps(db_path))
        if breakdown:
            calculation = breakdown.render()
            new_state["amount"] = float(breakdown.eligible)

    baseline_prompt_tokens = _measure_baseline_prompt_tokens(
        clean_query, query_vec, db_path, client, prior_history=prior_history
    )

    cached, stale_ids = None, []
    if not prompt_context:
        with contextlib.closing(get_connection(db_path)) as conn:
            cached, stale_ids = _lookup_semantic_cache(
                conn, gate_topic, cache_query, query_vec, current_hashes, cache_owner, exact=bool(extract or transport)
            )

    if cached is not None:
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
            _save_session_state(conn, session_id, new_state, travel)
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
            "requested_model": None,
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

    if extract:
        answer = extract(resolved_query, chunks, tier, _extract_amount(resolved_query))
        model_used = routed_model = "local_policy"
        routing_reason = "local_policy_search"
        prompt_tokens, completion_tokens, fallback_triggered = 0, 0, False
    else:
        prompt_state = {**new_state, "trip_context": prompt_context} if prompt_context else new_state
        sys_prompt, user_prompt = _build_optimized_prompt(resolved_query, prompt_state, chunks, calculation)
        answer, model_used, prompt_tokens, completion_tokens, fallback_triggered = _generate_with_retry_and_fallback(
            client, routed_model, user_prompt, sys_prompt,
            sleep_fn=sleep_fn, secondary_client=secondary_client,
        )

    if extract and not chunks:
        new_state, travel = prev_state, previous_travel
    elif answer.strip("* .").casefold() == "the reimbursement policies do not specify this":
        chunks = []
        new_state = {key: value for key, value in prev_state.items() if key != _ITINERARY_STATE_KEY}
    elif calculation:
        answer = calculation + "\n" + answer
    if prompt_context:
        new_state = {**prev_state, "active_topic": resolved_topic}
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
        _save_session_state(conn, session_id, new_state, travel)
        if chunks and not prompt_context:
            conn.execute(
                """
                INSERT INTO semantic_cache (
                    active_topic, query_text, query_embedding, answer,
                    policy_hashes_json, sources_json, model_used, owner
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    gate_topic,
                    cache_query,
                    query_vec.tobytes(),
                    answer,
                    json.dumps(policy_hashes),
                    json.dumps(chunks),
                    model_used,
                    cache_owner,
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
        "requested_model": routed_model if fallback_triggered else None,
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
    cache_owner: str = "",
    completed: list[dict[str, Any]] | None = None,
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
        cache_owner=cache_owner,
    )
    optimized_task = asyncio.to_thread(
        answer_query,
        query,
        f"{session_id}__optimized",
        "optimized",
        db_path,
        client,
        sleep_fn,
        cache_owner=cache_owner,
    )
    outcomes = await asyncio.gather(baseline_task, optimized_task, return_exceptions=True)
    if completed is not None:
        completed.extend(result for result in outcomes if isinstance(result, dict))
    for result in outcomes:
        if isinstance(result, BaseException):
            raise result
    baseline_res, optimized_res = outcomes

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


def reset_employee_data(owner: str, *, include_history: bool = False, db_path: Path = DB_PATH) -> int:
    """Clear one authenticated employee's cached answers and optionally their workspace."""
    if not re.fullmatch(r"[0-9a-f]{32}", owner):
        raise ValueError("Invalid employee scope.")
    with _DB_WRITE_LOCK, contextlib.closing(get_connection(db_path)) as conn:
        init_engine_tables(conn)
        conn.execute("BEGIN IMMEDIATE")
        removed = conn.execute("DELETE FROM semantic_cache WHERE owner = ?", (owner,)).rowcount
        if include_history:
            scope = (owner + ".*",)
            conn.execute("DELETE FROM session_state WHERE session_id GLOB ?", scope)
            conn.execute("DELETE FROM chat_history WHERE session_id GLOB ?", scope)
            conn.execute("DELETE FROM cost_ledger WHERE session_id GLOB ?", scope)
        conn.commit()
    return removed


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
