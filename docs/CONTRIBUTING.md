# Contributing to RECKON

## Workflow
- **`main` is the single source of truth.** Pull the latest `main` before starting edits and open changes against `main` using [`../.github/pull_request_template.md`](../.github/pull_request_template.md) (or commit cleanly if working directly).
- Keep every change scoped cleanly to its monorepo folder below.

## Conventional Commits
Prefix every commit message with one of:
- `feat:` — new feature or capability
- `fix:` — bug fix
- `refactor:` — code restructuring without behavior change
- `test:` — unit tests or load/eval benchmarks
- `docs:` — README, architecture notes, or contributor docs
- `chore:` — tooling, config, or repository maintenance

## Verification Gate
Before pushing or merging into `main`, run the evaluation suite and confirm all `11/11` tests pass:

```bash
python tests/test_eval_suite.py
```

## Monorepo Directory Layout

| Folder | Key Files | Scope |
| --- | --- | --- |
| `packages/reckon_core/` | `config.py`, `ingest.py`, `retrieval.py`, `engine.py` | Hybrid RAG, guardrails, AST calculator, slot state, cache, router, 8-stage costing |
| `apps/api/` | `main.py` | FastAPI HTTP routes, request/response schemas, policy upload endpoint |
| `apps/web/` | `index.html` | Single-page UI, Dual Race cards, 8-stage FinOps ledger view |
| `data/` | `policies.md` | Assumed HR reimbursement policy sections |
| `docs/` | `DECISIONS.md`, `CONTRIBUTING.md`, `assets/` | Engineering decision log, contributor guide, visual issue captures |
| `tests/` | `test_eval_suite.py`, `load_test.py` | Unit tests, 10-query accuracy-vs-cost benchmark, 100-query load test |
