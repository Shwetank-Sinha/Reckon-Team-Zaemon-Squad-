# RECKON — Cost-Efficient HR Reimbursement RAG Assistant

RECKON is a FinOps-instrumented Retrieval-Augmented Generation (RAG) assistant for HR reimbursement policies built with **Python 3.11 + FastAPI + SQLite (BLOBs + FTS5 WAL) + NumPy + Google GenAI (`google-genai`)**.

It runs **Unoptimized Baseline** and **RECKON Optimized** concurrently on the exact same query (`Dual Race Mode`), metering all 8 pipeline stages in Indian Rupees (`1 USD = ₹92.94`) to prove cost optimization **without** sacrificing policy accuracy.

---

## Architecture Highlights
- **Zero-Infra Hybrid Retrieval (`backend/ingest.py`, `backend/retrieval.py`):** Splits `data/policies.md` by `##` headers, enriches chunks with `[Policy Section: <topic>]`, embeds at 256 dims (`gemini-embedding-001`), L2-normalizes vectors in `float32` BLOBs, and fuses NumPy cosine similarity with SQLite FTS5 BM25 via **Reciprocal Rank Fusion (RRF)** + `active_topic` continuity boost.
- **SHA-256 Delta Ingestion:** Skips re-embedding unchanged policy sections and invalidates stale semantic cache entries automatically when `data/policies.md` changes.
- **Compact JSON Slot State (`session_state`):** Tracks `{active_topic, city_tier, amount}` per `session_id` instead of replaying raw chat transcripts.
- **Topic-Gated, Numeric & Negation-Guarded Semantic Cache (`semantic_cache`):** Gates by `active_topic`, checks cosine similarity `>= 0.88`, enforces normalized numbers, `city_tier`, and negation-cue matching, and verifies `sha256_hash` freshness—returning hits at `₹0` LLM cost.
- **Complexity Router & 4.5s Failover (`backend/engine.py`):** Routes single-rule lookups to `gemini-3.5-flash-lite` (`top_k=3`) and escalates multi-domain/arithmetic/multi-constraint queries to `gemini-3.8-flash` (`top_k=4`), with a `4.5s` client timeout (`RECKON_LLM_TIMEOUT_MS`), exponential backoff + jitter on HTTP `429`/`503`/`504`, and automatic fallback to `gemini-3.5-flash-lite` while preserving Baseline heavy-tier metering.
- **Centralized Config (`backend/config.py`):** All rate-card pricing, model names, thresholds, and retry parameters live in `backend/config.py` with `RECKON_*` `.env` overrides.

---

## Quickstart

### macOS / Linux (`bash` / `zsh`)
```bash
# 1. Create virtual environment & install dependencies
python3 -m venv .venv
source .venv/bin/activate
python -m pip install fastapi uvicorn google-genai numpy pydantic python-dotenv

# 2. Configure your Google AI Studio API key
cp .env.example .env
# Edit .env and set GEMINI_API_KEY=...

# 3. Run the automated test suite & 10-query KPI benchmark
python tests/test_eval_suite.py

# 4. Launch the FastAPI server + FinOps UI
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

### Windows (PowerShell)
```powershell
# 1. Create virtual environment & install dependencies
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install fastapi uvicorn google-genai numpy pydantic python-dotenv

# 2. Configure your Google AI Studio API key
Copy-Item .env.example .env
# Edit .env and set GEMINI_API_KEY=...

# 3. Run the automated test suite & 10-query KPI benchmark
.\.venv\Scripts\python.exe tests\test_eval_suite.py

# 4. Launch the FastAPI server + FinOps UI
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in your browser.

---

## API Endpoints

| Method | Path | Description | Request / Query | Response Highlights |
|---|---|---|---|---|
| `GET` | `/` | Serves the dual-ledger FinOps dashboard (`static/index.html`) | — | HTML single-page app |
| `POST` | `/api/chat` | Single-mode HR policy query (`optimized` or `baseline`) | `{session_id, query, mode}` | `answer`, `citations`, `state`, `model_used`, `cache_hit`, `latency_ms`, `cost_breakdown_inr`, `total_turn_cost_inr`, `savings_pct` |
| `POST` | `/api/chat/dual` | Runs Baseline and RECKON Optimized concurrently via `asyncio.gather` in isolated session namespaces | `{session_id, query}` | `{query, session_id, baseline, optimized, delta_inr, delta_latency_ms, savings_pct}` |
| `GET` | `/api/ledger` | Returns recent telemetry plus split Baseline vs. RECKON 8-stage summaries | `?limit=20` | `recent_turns`, `summary`, `dual_summary` (`baseline_ledger`, `optimized_ledger`, `net_saved_inr`, `overall_savings_pct`) |
| `POST` | `/api/reset` | Resets active session slots/history (`reset_all: false`) or wipes `cost_ledger`, `semantic_cache`, `session_state`, and `chat_history` while keeping KB `chunks` (`reset_all: true`) | `{session_id, reset_all}` | `{status, session_id, reset_all, cleared_cache, state}` |

---

## Accuracy-vs-Cost Benchmark (10-Query Golden Suite)

| Metric | Unoptimized Baseline | RECKON Optimized |
|---|---:|---:|
| Policy Grounded Accuracy | 100.0% | 100.0% |
| Avg Prompt Tokens / Turn | 411.1 | 145.2 (`-64.7%`) |
| Avg Cost / Turn (INR) | ₹0.3252 | ₹0.0320 |
| 10-Turn Total Cost (INR) | ₹3.2523 | ₹0.3203 |
| Semantic Cache Hit Rate | 0.0% | 10.0% |
| **Overall Cost Savings** | 0.00% | **90.15%** |

---

## License
Released under the [MIT License](LICENSE).
