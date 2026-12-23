# RECKON Codebase Context (Local-Only Reference)

This file is excluded from Git via `.git/info/exclude` and `.gitignore` for local AI/LLM upload context only.

## Repository Layout
- `backend/config.py` — Centralized env configuration, paths (`ROOT_DIR`, `DATA_DIR`, `STATIC_DIR`, `POLICIES_PATH`, `DB_PATH`), model constants (`EMBEDDING_MODEL`, `LITE_MODEL`, `STRONG_MODEL`, `BASELINE_MODEL`), thresholds (`RRF_K = 60`, `TOPIC_CONTINUITY_BOOST = 0.002`, `CACHE_SIMILARITY_THRESHOLD = 0.88`, `LLM_TIMEOUT_MS = 4500`), and INR rate card (`USD_TO_INR = 92.94`).
- `backend/ingest.py` — `parse_policy_sections`, `ingest_policies` (256-dim embeddings + SHA-256 delta hashing + SQLite `chunks` & `chunks_fts`), `get_connection` (WAL + `busy_timeout=5000`), `get_genai_client`, `get_secondary_genai_client`.
- `backend/retrieval.py` — `hybrid_search` combining NumPy cosine similarity and SQLite FTS5 BM25 via Reciprocal Rank Fusion (`RRF_K`) plus topic-continuity boost.
- `backend/engine.py` — Pre-LLM `check_security_guardrail`, deterministic `_try_python_calculator` (`_safe_eval_arithmetic`, `_load_policy_caps`), `_check_clarification_needed`, 3-slot JSON session state (`{active_topic, city_tier, amount}`), topic-gated numeric/negation/SHA-256 guarded `semantic_cache`, `classify_query_complexity`, `_generate_with_retry_and_fallback`, 8-stage `_calculate_stage_costs`, `answer_query`, `run_dual_chat`, `reset_session_or_all`, and `invalidate_stale_cache`.
- `backend/main.py` — FastAPI routes: `GET /`, `POST /api/chat`, `POST /api/chat/dual`, `GET /api/ledger`, `POST /api/reset`, `POST /api/policies/upload`.
- `static/index.html` — Single-page Dual-Race FinOps dashboard with side-by-side Baseline vs. RECKON cards, XSS-safe Markdown rendering, 8-stage INR breakdown table, stacked cost bar, and recent telemetry.
- `data/policies.md` — 5 HR reimbursement policy sections (`Domestic Travel & Stay`, `Remote & Home Desk`, `Upskilling & Exams`, `Local Transit & Fitness`, `Approvals & Payout`).
- `tests/test_eval_suite.py` — 11 deterministic unit tests + 10-query Accuracy-vs-Cost benchmark runner (`--live` optional).
- `tests/load_test.py` — 100-query concurrent SQLite WAL scalability load test.
- `temp/DECISIONS.md` — Architecture decision log and visual build journal (`temp/assets/`).
- `README.md`, `requirements.txt`, `.env.example`, `.gitignore`, `.gitattributes`, `LICENSE`.
