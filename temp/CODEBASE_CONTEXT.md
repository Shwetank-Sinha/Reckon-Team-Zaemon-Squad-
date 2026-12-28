# RECKON Codebase Context

This tracked reference describes the current working tree. See [engineering decisions](DECISIONS.md) for rationale and measured results, the [audit](RECKON-audit-809d156.md) for open findings and [AGENTS.md](../AGENTS.md) for when to update these records.

## Hackathon scope and evidence

The [supplied brief](HACKATHON_REQUIREMENTS.txt) requires policy RAG, stored multi-turn context, transparent accounting across eight cost stages and lower cost per conversation with quality preserved. Reimbursement is the demonstration domain. Live employee data and production HR or payroll integration are outside scope.

The [current audit](RECKON-audit-809d156.md#requirement-coverage) maps the six requirements and four deliverables to code at `47f9f7e`. Its [priorities](RECKON-audit-809d156.md#work-before-judging) supersede the original sprint plan. The engine supports the local walkthrough. Additional probes identified calculator and clarification failures. The employee dashboard now aggregates costs across the signed-in employee's sessions.

## Repository Layout
- [`authority_dashboard/`](../authority_dashboard/README.md) — Run `python -m authority_dashboard.offline` on port 3360. The older `authority_dashboard.demo` command is an alias. Set up the first authority at `/authority`, choose **Add employee** and use `/` for chat. The inbox starts empty. Accounts, audit history and reviews persist in `private/offline-audit.db`. The engine uses a separate `private/offline.db` for feature hashing, FTS5 search, cached policy excerpts and employee costs. Browser tabs generate their own thread IDs. For the Gemini server, create the first authority with `python -m authority_dashboard admin "Local Reviewer"`. Run `python -m unittest authority_dashboard.test_dashboard` for offline HTTP tests.
- `backend/config.py` — Centralized env configuration, paths (`ROOT_DIR`, `DATA_DIR`, `STATIC_DIR`, `POLICIES_PATH`, `DB_PATH`), model constants (`EMBEDDING_MODEL`, `LITE_MODEL`, `STRONG_MODEL`, `BASELINE_MODEL`), thresholds (`RRF_K = 60`, `TOPIC_CONTINUITY_BOOST = 0.002`, `CACHE_SIMILARITY_THRESHOLD = 0.88`, `LLM_TIMEOUT_MS = 4500`), and INR rate card (`USD_TO_INR = 92.94`).
- `backend/ingest.py` — `parse_policy_sections`, `ingest_policies` (256-dim embeddings + SHA-256 delta hashing + SQLite `chunks` & `chunks_fts`), `get_connection` (WAL + `busy_timeout=5000`), `get_genai_client`, `get_secondary_genai_client`.
- `backend/retrieval.py` — `hybrid_search` combines NumPy cosine similarity and SQLite FTS5 BM25 via reciprocal rank fusion. Optimized retrieval boosts topic continuity and relevant policy subsections.
- `backend/policy.py` — Selects relevant subsections (including multi-city trip queries), recognizes specific unsupported questions and uses decimal arithmetic for supported domestic claim breakdowns.
- `backend/understanding.py` — Repairs spelling, joined names and shorthand using Babel's offline English territory names, configured destinations and reimbursement vocabulary. The engine applies the explicit domestic and international bands, then the §1.6 Band C default for other recognized foreign countries. Optimized chat resolves short replies before routing. A nullable SQLite column, `session_state.travel_context`, holds destinations, intent, expense category, durations, currencies and pending clarification. Existing databases acquire the column on initialization. The API still returns the public slots and any pending itinerary.
- `backend/engine.py` reads current SQLite clauses for travel budgets and two-destination comparisons. It records the original question in the ledger and uses resolved wording for retrieval and cache checks. A travel day, hotel night and eligible meal day are separate quantities.
- `backend/engine.py` — `answer_query` handles security, greetings and known scope gaps before retrieval. Optimized mode also handles clarification and simple/multi-leg arithmetic (`_try_python_calculator`) locally, exposes `requested_model` on fallback, retains `active_topic`, `city_tier` and `amount`, guards semantic cache reuse, and routes generation to Lite or Strong.
- `backend/main.py` — FastAPI binds chat, cache ownership, ledger and session resets to local employee accounts. Policy uploads, shared cache clearing and global reset require authority access. Startup initializes tables. Policy sync runs on unblocked chat and upload. Both chat routes write one audit record per completed or failed request. Each includes available replies. The inbox polls the local server every three seconds. Review history survives resets in the ignored `authority_dashboard/private/audit.db`.
- `static/index.html` — Single-page Dual-Race FinOps dashboard with side-by-side Baseline vs. RECKON cards, XSS-safe Markdown rendering, explicit `model_used` + `fallback from <requested>` pills, 8-stage INR breakdown table, stacked cost bar, and recent telemetry.
- `data/policies.md` — Two policy chapters with 11 subsections. Sections 1.1–1.6 cover domestic and international business travel. Sections 2.1–2.5 cover approvals, receipts, payouts, partial approvals, exclusions and fraud.
- `tests/test_eval_suite.py` — Python spec for 40 cases and 77 turns per mode. Each turn defines the query, route, state, evidence and answer assertions.
- `tests/test_understanding.py` — Run `python -m unittest tests.test_understanding` to replay the Nepal and Switzerland dual chat, misspellings, cache hits, policy changes, missing destinations, session resets and database upgrades offline.
- `tests/eval_runner.py` — Replays cases in isolated SQLite databases, checks provider calls and ledger entries, and scores retrieval, citations and answers separately.
- `tests/eval_models.py` — Local extractive model and simulated embeddings used by offline evaluation and load testing.
- `tests/load_test.py` — 100-query concurrent SQLite WAL scalability load test.
- [`temp/HACKATHON_REQUIREMENTS.txt`](HACKATHON_REQUIREMENTS.txt) — Original hackathon requirements, including the repeated success criteria in the supplied text.
- [`temp/audit_replay.py`](audit_replay.py) — Offline analysis of the existing 76-turn workload, including the six multi-turn threads. Reprices both modes using common local rates and counts actual hybrid searches. Optional variants change one component at a time in memory.
- `temp/assets/` — Historical UI screenshots referenced by the engineering journal.
- The local video workspace was removed on 27 December 2026 after the exported video was archived elsewhere. No video renderer, capture, soundtrack or MP4 is currently tracked here.
- `README.md`, `requirements.txt`, `.env.example`, `.gitignore`, `.gitattributes`, `LICENSE`.

## Verification from the repository root

Run `python tools/codebase-map/build.py` to refresh the offline [knowledge graph](../tools/codebase-map/README.md). Open `tools/codebase-map/index.html` locally. The builder writes the tracked `tools/codebase-map/KNOWLEDGE_GRAPH.json` export plus local `graph.json`, `GRAPH_REPORT.md` and `index.html` outputs. The static snapshot covers the Python backend, dashboard and policy data. Press `/` to search source or select **Find path** to trace a route.

Run `python tests/test_eval_suite.py` for the offline benchmark or `python -m unittest discover` for test discovery. Use `--spec` on the evaluation script to print the expanded JSON contract. The separate `--live` option sends prompts and policy text to Gemini and can incur charges. Run `python tests/load_test.py` for the concurrent workload.

For the [audit tables](RECKON-audit-809d156.md#six-scripted-conversations), set `$env:PYTHONHASHSEED = "0"` in PowerShell and run `python temp/audit_replay.py --variants`. The script prints JSON using temporary databases and the local provider. The replay scores answer patterns across variants. Use the strict suite for routing, state, citation and ledger assertions.

### Archived local dashboard demo

Screenshot 4 documents the original compound itinerary gap. Optimized chat now resolves supported hotel and meal rates per leg with a local SQLite policy lookup. Pending legs are saved in the nullable `session_state.pending_itinerary` column and cleared on reset or a topic switch. Compound itinerary turns bypass semantic caching. See `tests/test_itinerary.py` for offline chat coverage.

The one-minute dashboard demo was archived outside this repository. It followed two turns in optimized mode; the prices shown in its ledger were estimates and provider behavior was simulated.

The capture and render commands were removed with the archived video workspace. The user-provided dashboard screenshot remains a conversation asset and is not present locally.

### Asset cleanup · 27 December 2026

The exact local video workspace was deleted after the user confirmed the exported video was stored elsewhere. The shared screenshot could not be copied because no attachment file was available in the workspace; the finding is recorded in `DECISIONS.md` and the audit.

Correction · The screenshot is now retained at `temp/assets/04-compound-itinerary-dashboard.png`.
