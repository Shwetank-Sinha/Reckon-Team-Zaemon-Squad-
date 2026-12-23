# Contributing to RECKON (24-Hour Sprint Workflow)

## Branch Rules
- **Never push directly to `main`.** `main` is our stable, demo-ready branch.
- **Branch off `develop`.** Pull the latest `develop` (or check out your assigned `feat/*` branch below) before starting work.
- **Open a PR into `develop`.** Once verified, open a Pull Request targeting `develop` using [`../.github/pull_request_template.md`](../.github/pull_request_template.md).

## Conventional Commits
Prefix every commit message with one of:
- `feat:` — new feature or capability
- `fix:` — bug fix
- `refactor:` — code restructuring without behavior change
- `test:` — unit tests or load/eval benchmarks
- `docs:` — README, comments, or contributor docs
- `chore:` — tooling, config, or repository maintenance

## Verification Gate Before PR
Before opening or merging a PR into `develop`, run the evaluation suite and confirm all `11/11` tests pass:

```bash
python tests/test_eval_suite.py
```

## Parallel Sprint Branch Ownership

| Branch | Owned Files | Scope |
| --- | --- | --- |
| `feat/rag-retrieval` | `packages/reckon_core/ingest.py`, `packages/reckon_core/retrieval.py`, `data/policies.md` | Chunking, 256-dim embeddings, FTS5 BM25 + RRF retrieval, policy docs |
| `feat/engine-routing-guardrails` | `packages/reckon_core/engine.py`, `packages/reckon_core/config.py` | Guardrails, calculator, slot state, semantic cache, router, 8-stage costing |
| `feat/api-endpoints` | `apps/api/main.py` | FastAPI routes, request/response schemas, policy upload endpoint |
| `feat/dashboard-ui` | `apps/web/index.html` | Single-page UI, Dual Race cards, 8-stage FinOps ledger view |
| `feat/tests-benchmarks` | `tests/test_eval_suite.py`, `tests/load_test.py` | Unit tests, 10-query accuracy-vs-cost benchmark, 100-query load test |
