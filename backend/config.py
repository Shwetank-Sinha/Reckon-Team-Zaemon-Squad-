"""Centralized configuration, rate cards, and thresholds for RECKON (with .env overrides)."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
STATIC_DIR = ROOT_DIR / "static"
_DEFAULT_DB_PATH = "/tmp/reckon.db" if os.getenv("VERCEL") else str(DATA_DIR / "reckon.db")
DB_PATH = Path(os.getenv("RECKON_DB_PATH", _DEFAULT_DB_PATH))

load_dotenv(ROOT_DIR / ".env")

POLICY_YEAR = os.getenv("RECKON_POLICY_YEAR", "2026").strip() or "2026"
_POLICY_SOURCES = {"2026": "policies.md", "2025": "policies_2025.md"}
_DEFAULT_POLICY_FILE = _POLICY_SOURCES.get(POLICY_YEAR, _POLICY_SOURCES["2026"])
POLICIES_PATH = Path(os.getenv("RECKON_POLICIES_PATH", str(DATA_DIR / _DEFAULT_POLICY_FILE)))


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    return float(raw) if raw else default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


def _env_str(name: str, default: str) -> str:
    raw = os.getenv(name, "").strip()
    return raw if raw else default


# API Keys (loaded from .env / environment; never commit real keys)
GEMINI_API_KEY = _env_str("GEMINI_API_KEY", "")
GEMINI_API_KEY_SECONDARY = _env_str("GEMINI_API_KEY_SECONDARY", "")

# Models & Embeddings
EMBEDDING_MODEL = _env_str("RECKON_EMBEDDING_MODEL", "gemini-embedding-001")
EMBEDDING_DIM = _env_int("RECKON_EMBEDDING_DIM", 256)
LITE_MODEL = _env_str("RECKON_FAST_MODEL", "gemini-3.5-flash-lite")
STRONG_MODEL = _env_str("RECKON_REASONING_MODEL", "gemini-3.8-flash")
BASELINE_MODEL = _env_str("RECKON_BASELINE_MODEL", STRONG_MODEL)

# Retrieval & Semantic Cache Thresholds
RRF_K = _env_int("RECKON_RRF_K", 60)
TOPIC_CONTINUITY_BOOST = _env_float("RECKON_TOPIC_BOOST", 0.002)
CACHE_SIMILARITY_THRESHOLD = _env_float("RECKON_CACHE_SIM_THRESHOLD", 0.88)
OPTIMIZED_FAST_TOP_K = _env_int("RECKON_FAST_TOP_K", 3)
OPTIMIZED_REASONING_TOP_K = _env_int("RECKON_REASONING_TOP_K", 4)
BASELINE_TOP_K = _env_int("RECKON_BASELINE_TOP_K", 5)

# Retry & Resilience
LLM_MAX_RETRIES = _env_int("RECKON_LLM_MAX_RETRIES", 2)
REASONING_MAX_RETRIES = _env_int("RECKON_REASONING_MAX_RETRIES", 1)
LLM_BASE_DELAY_SEC = _env_float("RECKON_LLM_BASE_DELAY_SEC", 0.8)
LLM_JITTER_MAX_SEC = _env_float("RECKON_LLM_JITTER_MAX_SEC", 0.25)
LLM_TIMEOUT_MS = _env_int("RECKON_LLM_TIMEOUT_MS", 4500)

# Published Production Rate Card (INR, 1 USD = ₹92.94)
USD_TO_INR = _env_float("RECKON_USD_TO_INR", 92.94)

# Baseline heavy tier (gpt-4o equivalent + Pinecone + Cohere Rerank + large embed)
BASELINE_INPUT_PER_1M = _env_float("RECKON_BASELINE_INPUT_PER_1M", 232.35)
BASELINE_OUTPUT_PER_1M = _env_float("RECKON_BASELINE_OUTPUT_PER_1M", 929.40)
BASELINE_PINECONE_PER_QUERY = _env_float("RECKON_BASELINE_PINECONE_PER_QUERY", 0.001487)
BASELINE_COHERE_RERANK_PER_SEARCH = _env_float("RECKON_BASELINE_COHERE_PER_SEARCH", 0.18588)
BASELINE_EMBED_PER_1M = _env_float("RECKON_BASELINE_EMBED_PER_1M", 12.08)

# Optimized tiers (gemini-3.5-flash-lite / gemini-3.8-flash + local SQLite RRF + DO 4GB VM)
FAST_INPUT_PER_1M = _env_float("RECKON_FAST_INPUT_PER_1M", 13.94)
FAST_OUTPUT_PER_1M = _env_float("RECKON_FAST_OUTPUT_PER_1M", 55.76)
REASONING_INPUT_PER_1M = _env_float("RECKON_REASONING_INPUT_PER_1M", 69.71)
REASONING_OUTPUT_PER_1M = _env_float("RECKON_REASONING_OUTPUT_PER_1M", 348.53)
OPTIMIZED_EMBED_PER_1M = _env_float("RECKON_OPTIMIZED_EMBED_PER_1M", 1.86)
INFRA_PER_TURN = _env_float("RECKON_INFRA_PER_TURN", 0.02231)

# Amortized Stage 01 (KB Ingestion) & Stage 06 (Context State/Assembly) rates (INR)
KB_EST_TOKENS = _env_int("RECKON_KB_EST_TOKENS", 1200)
KB_AMORTIZED_MONTHLY_QUERIES = _env_int("RECKON_KB_AMORTIZED_MONTHLY_QUERIES", 10_000)
STAGE_04_LOCAL_RETRIEVAL_PER_QUERY = _env_float("RECKON_LOCAL_RETRIEVAL_PER_QUERY", 0.00012)
BASELINE_CONTEXT_PER_1K_TOKENS = _env_float("RECKON_BASELINE_CONTEXT_PER_1K_TOKENS", 0.0035)
OPTIMIZED_CONTEXT_PER_1K_TOKENS = _env_float("RECKON_OPTIMIZED_CONTEXT_PER_1K_TOKENS", 0.0008)

# Policy Location Vocabularies (mirrors data/policies.md Section 1)
METRO_CITIES: tuple[str, ...] = (
    "mumbai",
    "delhi",
    "new delhi",
    "ncr",
    "gurugram",
    "gurgaon",
    "noida",
    "bengaluru",
    "bangalore",
    "hyderabad",
    "chennai",
    "kolkata",
    "calcutta",
    "pune",
    "ahmedabad",
)
TIER2_CITIES: tuple[str, ...] = (
    "jaipur",
    "indore",
    "kochi",
    "cochin",
    "chandigarh",
    "lucknow",
    "surat",
    "nagpur",
    "bhopal",
    "coimbatore",
    "visakhapatnam",
    "vizag",
    "mysuru",
    "mysore",
    "patna",
    "bhubaneswar",
    "vadodara",
    "udaipur",
    "goa",
    "guwahati",
    "thiruvananthapuram",
    "nashik",
    "rajkot",
    "madurai",
    "varanasi",
    "agra",
    "amritsar",
    "dehradun",
    "ranchi",
    "raipur",
)
BAND_A_LOCATIONS: tuple[str, ...] = (
    "usa",
    "united states",
    "america",
    "u.s.",
    "new york",
    "san francisco",
    "chicago",
    "seattle",
    "boston",
    "uk",
    "united kingdom",
    "britain",
    "england",
    "london",
    "manchester",
    "switzerland",
    "zurich",
    "geneva",
    "singapore",
    "japan",
    "tokyo",
    "osaka",
    "australia",
    "sydney",
    "melbourne",
    "western europe",
    "luxembourg",
    "monaco",
    "liechtenstein",
    "france",
    "paris",
    "germany",
    "berlin",
    "frankfurt",
    "munich",
    "netherlands",
    "amsterdam",
    "ireland",
    "dublin",
    "italy",
    "rome",
    "milan",
    "spain",
    "madrid",
    "barcelona",
    "belgium",
    "brussels",
    "austria",
    "vienna",
)
BAND_B_LOCATIONS: tuple[str, ...] = (
    "uae",
    "united arab emirates",
    "dubai",
    "abu dhabi",
    "qatar",
    "doha",
    "south korea",
    "korea",
    "seoul",
    "hong kong",
    "malaysia",
    "kuala lumpur",
)
BAND_C_LOCATIONS: tuple[str, ...] = (
    "kenya",
    "nairobi",
    "brazil",
    "sao paulo",
    "rio",
    "mexico",
    "thailand",
    "bangkok",
    "indonesia",
    "jakarta",
    "bali",
    "egypt",
    "cairo",
    "south africa",
    "cape town",
    "johannesburg",
    "nigeria",
    "lagos",
    "vietnam",
    "hanoi",
    "philippines",
    "manila",
    "sri lanka",
    "colombo",
    "nepal",
    "kathmandu",
    "bangladesh",
    "dhaka",
    "turkey",
    "istanbul",
    "poland",
    "warsaw",
    "argentina",
    "chile",
    "colombia",
    "peru",
    "oman",
    "muscat",
    "saudi arabia",
    "riyadh",
    "taiwan",
    "taipei",
    "china",
    "beijing",
    "shanghai",
    "canada",
    "toronto",
    "vancouver",
    "rest of world",
)
