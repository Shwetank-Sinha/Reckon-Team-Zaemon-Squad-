# RECKON Codebase Context

### Public deployment

`api/index.py` imports `backend.main:app` for Vercel's Python runtime. `vercel.json` routes all paths to that entrypoint and enables `RECKON_PUBLIC_ACCESS=1`. In public mode, `authority_dashboard.routes` supplies stable demo identities and redirects login URLs directly to `/` or `/authority`; the landing page at `/showcase` links to both dashboards. Local mode still uses the SQLite account/session flow unless the same environment variable is explicitly enabled.

The deployment configuration is committed and pushed, but the Vercel CLI is not authenticated in this workspace. A production or temporary URL therefore does not yet exist from this session.

On Vercel, the authority audit database uses `/tmp/reckon-audit.db`; local runs continue to use `authority_dashboard/private/audit.db` unless `RECKON_AUDIT_PATH` overrides it. Vercel `/tmp` storage is ephemeral and should not be treated as persistent audit history.

The public production URL is `https://reckon-team-zaemon-squad.vercel.app`. Live checks confirmed the landing page, user dashboard, supervisor dashboard, and employee-login redirect are reachable without Vercel authentication.

This tracked reference describes the current working tree. See [engineering decisions](DECISIONS.md) for rationale and measured results, the [audit](RECKON-audit-809d156.md) for open findings and [AGENTS.md](../AGENTS.md) for when to update these records.

## Hackathon scope and evidence

The [supplied brief](HACKATHON_REQUIREMENTS.txt) requires policy RAG, stored multi-turn context, transparent accounting across eight cost stages and lower cost per conversation with quality preserved. Reimbursement is the demonstration domain. Live employee data and production HR or payroll integration are outside scope.

The [current audit](RECKON-audit-809d156.md#requirement-coverage) maps the six requirements and four deliverables to code at `47f9f7e`. Its [priorities](RECKON-audit-809d156.md#work-before-judging) supersede the original sprint plan. The engine supports the local walkthrough. Additional probes identified calculator and clarification failures. The employee dashboard now aggregates costs across the signed-in employee's sessions.

## Repository Layout
- The active local app runs Gemini mode at `http://127.0.0.1:3358/` with the authority inbox at `/authority`. The offline server on 3360 was stopped at the user's request. Authority alerts fire only for blocked attempts or suspected breaches. Routine chats still appear silently in the inbox. Desktop notifications require browser permission and an open dashboard.
- [`authority_dashboard/`](../authority_dashboard/README.md) — Run `python -m authority_dashboard.offline` on port 3360. The older `authority_dashboard.demo` command is an alias. Set up the first authority at `/authority`, choose **Add employee** and use `/` for chat. The inbox starts empty. Accounts, audit history and reviews persist in `private/offline-audit.db`. The engine uses a separate `private/offline.db` for feature hashing, FTS5 search, cached policy excerpts and employee costs. Browser tabs generate their own thread IDs. For the Gemini server, create the first authority with `python -m authority_dashboard admin "Local Reviewer"`. Run `python -m unittest authority_dashboard.test_dashboard` for offline HTTP tests.
- `backend/config.py` — Centralized env configuration, paths (`ROOT_DIR`, `DATA_DIR`, `STATIC_DIR`, `POLICIES_PATH`, `DB_PATH`), model constants (`EMBEDDING_MODEL`, `LITE_MODEL`, `STRONG_MODEL`, `BASELINE_MODEL`), thresholds (`RRF_K = 60`, `TOPIC_CONTINUITY_BOOST = 0.002`, `CACHE_SIMILARITY_THRESHOLD = 0.88`, `LLM_TIMEOUT_MS = 4500`), and INR rate card (`USD_TO_INR = 92.94`).
- `backend/ingest.py` — `parse_policy_sections`, `ingest_policies` (256-dim embeddings + SHA-256 delta hashing + SQLite `chunks` & `chunks_fts`), `get_connection` (WAL + `busy_timeout=5000`), `get_genai_client`, `get_secondary_genai_client`.
- `backend/retrieval.py` — `hybrid_search` combines NumPy cosine similarity and SQLite FTS5 BM25 via reciprocal rank fusion. Optimized retrieval boosts topic continuity and relevant policy subsections.
- `backend/policy.py` — Selects relevant subsections (including multi-city trip queries), recognizes specific unsupported questions and uses decimal arithmetic for supported domestic claim breakdowns.
- `backend/understanding.py` — Repairs spelling, joined names and shorthand using Babel's offline English territory names, configured destinations and reimbursement vocabulary. The engine applies the explicit domestic and international bands, then the §1.6 Band C default for other recognized foreign countries. Optimized chat resolves short replies before routing. A nullable SQLite column, `session_state.travel_context`, holds destinations, intent, expense category, durations, currencies and pending clarification. Existing databases acquire the column on initialization. The API still returns the public slots and any pending itinerary.
- `backend/engine.py` reads current SQLite clauses for travel budgets and two-destination comparisons. It records the original question in the ledger and uses resolved wording for retrieval and cache checks. A travel day, hotel night and eligible meal day are separate quantities.
- `authority_dashboard/offline.py` provides local feature hashing, targeted policy clauses and clarifications. Both offline Dual Race lanes resolve follow-ups and run the shared calculator in separate sessions. Baseline searches without caching. Optimized local reuse requires an exact versioned query with matching context and current policy evidence. The Gemini baseline still uses transcript replay. Employee chat checks `/auth/info` to identify the offline server. Run `python -m unittest authority_dashboard.test_offline_answers` for local answer regressions.
- `backend/engine.py` — `answer_query` handles security, greetings and known scope gaps before retrieval. Optimized mode also handles clarification and simple/multi-leg arithmetic (`_try_python_calculator`) locally, exposes `requested_model` on fallback, retains `active_topic`, `city_tier` and `amount`, guards semantic cache reuse, and routes generation to Lite or Strong.
- `backend/main.py` — FastAPI binds chat, cache ownership, ledger and session resets to local employee accounts. Policy uploads, shared cache clearing and global reset require authority access. Startup initializes tables. Policy sync runs on unblocked chat and upload. Both chat routes write one audit record per completed or failed request. Each includes available replies. The inbox polls the local server every three seconds. Review history survives resets in the ignored `authority_dashboard/private/audit.db`.
- `static/index.html` — Single-page Dual-Race FinOps dashboard with side-by-side Baseline vs. RECKON cards, XSS-safe Markdown rendering, explicit `model_used` + `fallback from <requested>` pills, 8-stage INR breakdown table, stacked cost bar, and recent telemetry.
- `authority_dashboard/web/assets/` — FastAPI serves `base.css`, `tide.svg`, `glass.js`, `motion.js` and the local DM Sans fallback under `/authority-assets/`. The font license is in `DM-Sans-LICENSE.txt`. Glass controls use SVG refraction in Chromium within a size budget, with frosted or solid fallbacks. Motion preferences apply to selections, messages, dialogs and mobile detail transitions.
- `theme.js` runs before the stylesheets on sign-in, employee chat and authority review. It follows the system light or dark preference until the user selects a theme. The sun and moon switch saves `reckon.theme` in browser local storage and updates other tabs on the same origin. `theme.css` styles dark mode, the switch and the short theme transition.
- `app.css` styles the centered sign-in card and authority inbox. Four filter buttons with counts sit above the searchable queue and conversation. On phones, selecting a message opens a separate detail view.
- `static/index.html` uses `chat.css` for the employee workspace. The mode selector sits in the toolbar. The desktop chat and ledger split is 48/52. Suggested questions fill the input for editing. Clear chat restores the welcome screen. Cost estimates across the employee’s chats appear above a breakdown that switches between the latest turn and cumulative totals.
- `data/policies.md` — Two chapters with 15 subsections. Sections 1.1–1.6 cover city tiers, hotel and meal limits, transit, mixed trips and international bands. Sections 1.7–1.10 cover flights, local travel and transfers, trains, and rental cars and mileage. New transport limits are demo assumptions pending review. Sections 2.1–2.5 cover approvals, receipts, payouts, partial approvals, exclusions and fraud.
- `backend/policy.py` maps transport modes to their fare sections. `backend/engine.py` sends transport budgets through retrieval, scopes transport cache hits to exact queries and uses the destination of a simple origin-to-destination route for domestic fare classification. The Gemini app checks for changed sections before each unblocked chat. `tests/eval_runner.py` checks all 15 section labels and derives the expected unchanged count from the policy index.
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

Screenshot 4 documents the original compound itinerary gap. Optimized chat resolves supported hotel and meal rates per leg with a local SQLite policy lookup. The latest completed trip lives in `session_state.travel_context` under `itinerary`. During a clarification the legs live in `session_state.pending_itinerary`. Short total requests and named night or eligible meal day replies reuse the trip in the same thread. The calculator rereads policy rates and bypasses semantic caching. Clear chat removes both forms of trip context. See `tests/test_itinerary.py` for existing offline itinerary coverage.

The one-minute dashboard demo was archived outside this repository. It followed two turns in optimized mode; the prices shown in its ledger were estimates and provider behavior was simulated.

The capture and render commands were removed with the archived video workspace. The user-provided dashboard screenshot remains a conversation asset and is not present locally.

### Asset cleanup · 27 December 2026

The exact local video workspace was deleted after the user confirmed the exported video was stored elsewhere. The shared screenshot could not be copied because no attachment file was available in the workspace; the finding is recorded in `DECISIONS.md` and the audit.

Correction · The screenshot is now retained at `temp/assets/04-compound-itinerary-dashboard.png`.

### Public knowledge graph deployment · 28 December 2026

The interactive codebase knowledge graph is publicly hosted on Vercel at `https://reckon-knowledge-graph.vercel.app` (project `reckon-knowledge-graph` under `ZAIMON SQUAD`). It builds from GitHub `main` via `python3 tools/codebase-map/build.py` and serves `tools/codebase-map/index.html` with no authentication required.


### Blue theme and loading indicators ? 28 December 2026

The chat loader in static/index.html shows a separate labeled changing shape for each requested mode. chat.css defines the loop and reduced-motion fallback. theme.css provides blue accents and a black background with dark glass surfaces. The dual endpoint returns both results together, so both indicators remain pending until that response completes.

- `static/index.html` keeps the original screenshot layout: edge-to-edge employee chat and FinOps ledger with a 48.5/51.5 split. `authority_dashboard/web/assets/chat.css` provides the flat compact layout; `theme.css` restores the employee light green palette and styles the existing AMOLED dark mode. The request loader, chat modes and Gemini endpoints are unchanged.

- The employee UI uses the original chat styling from [`authority_dashboard/web/assets/chat.css`](../authority_dashboard/web/assets/chat.css). The current template keeps the role-aware sign-out, dark-mode switch, Gemini chat behaviors, ledger interactions and request loader. Theme-specific employee dark styling is in `theme.css`.

- The employee UI is back on the prior RECKON layout and `chat.css` rules after the user's one-step visual revert. Current Gemini, auth, theme, loader and ledger code remain intact.

- [`authority_dashboard/web/showcase.html`](../authority_dashboard/web/showcase.html) is the public project hub at `/showcase`. Unauthenticated `/` redirects there; an employee session at `/` serves the chat UI. The hub links to employee sign-in and `/authority`, which redirects unauthenticated supervisors to `/login/admin`. Both role sign-in pages and the employee/supervisor headers link back to the hub. The Gemini server is active on port 3358; port 3360 remains the separate offline demo and was not started.
- The landing page uses `assets/showcase.css` and the shared theme switch. Its two actions open `/login/employee` and `/authority`. The local `showcase.mp4` and `showcase-poster.jpg` are public presentation assets. `showcase.js` controls muted playback, honors reduced motion and samples the current frame into a small canvas for ambient background color. The demo footage is prerecorded and independent of the active Gemini server.

### Employee data controls

In `static/index.html`, **Clear chat** calls `/api/reset` for the current thread. **Reset data** calls `POST /api/reset/mine` for the authenticated employee. `backend/engine.py` uses `reset_employee_data` to delete semantic cache rows by owner. With `include_history` enabled, it also clears the employee's session state, engine chats and cost ledger across all threads. Supervisor history and shared policy chunks are separate.

### Supervisor dashboard reset

At `/authority`, **Reset data** captures the latest turn ID when the dialog opens. `POST /authority/reset` requires a supervisor session. The reset action stores this ID in `inbox_resets` under the account owner. The restore action removes that marker. The feed returns `through` so polling tabs can reset their filters and selection. Counts, lists, alerts, detail navigation and review writes respect the marker. The global latest ID still advances independently so restoring history does not replay old alerts. Employee caches and shared audit records are unchanged.

### Private trip memory

[`backend/trip_memory.py`](../backend/trip_memory.py) interprets corrections, scope changes, price reports and approval reports. The existing `session_state.travel_context` JSON stores a `memory` object with `active_entity`, `actual_expenses`, `calculation_scope`, `approval_context`, `missing_information`, `conversation_summary`, `previous_calculation` and `context_confidence`. Optional `pending_update` and `change_inr` capture an incomplete edit and the last comparable difference. Older sessions can derive the summary from existing legs. No migration is needed.

[`backend/engine.py`](../backend/engine.py) reads current policy chunks for caps, overages and approval routes. It passes selected facts to contextual optimized prompts and skips semantic cache reads and writes for them. The live baseline keeps its transcript. Private slots stay out of the public session state. Clearing the thread removes them. Run `python -X utf8 -m unittest tests.test_itinerary` for isolated travel checks.

The active `data/policies.md` source is labeled 2026. `data/policies_2025.md` preserves the same 15 subsection layout with historical amounts. `RECKON_POLICY_YEAR=2025` selects the historical source. `authority_dashboard/web/assets/portal.css` gives employee and supervisor portals the landing-page paper, blue, glass-surface and reduced-transparency visual language.

Loopback Gemini sign-in exposes `demo_auth=true` from `/auth/info`. Login accepts any submitted credentials and creates a sanitized local demo identity. `local_demo_login` checks both client and URL hosts, so the bypass is unavailable to non-loopback requests.

### Presenter guide

Open [DEMO_PROMPTS.html](../DEMO_PROMPTS.html) directly in a browser. The standalone guide contains an eight-prompt shortcut, a 16-prompt walkthrough and six optional sequences. It copies one prompt at a time and links to the local showcase, employee portal and supervisor inbox on port 3358. The presenter controls submission and review.
