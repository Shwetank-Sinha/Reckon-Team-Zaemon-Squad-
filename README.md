- **Live App:** https://reckon-team-zaemon-squad.vercel.app/showcase
- **Optimisation write-up:** https://drive.google.com/file/d/156UAHzGZidcucduhNKJMgzTY1myC1Wu6/view?usp=sharing
- **Quality report:** https://drive.google.com/file/d/1WyYbohJvb1AZMkSRZmCiq-mPbodXRTxO/view?usp=sharing
- **RECKON code graph:** https://reckon-knowledge-graph.vercel.app/
- **Demo Video:** https://drive.google.com/file/d/1xjVnua_Z-y5McOu6fhrAF6nCD44p_-fb/view?usp=sharing
- **Presentation (PPT):** https://drive.google.com/file/d/1esrQSekekEcCOhwCuin8vaLwPniPA3RK/view?usp=sharing

## Hackathon requirements and what we made

Reference: [temp/HACKATHON_REQUIREMENTS.txt](temp/HACKATHON_REQUIREMENTS.txt)

- **RAG over assumed HR policies:** Built a reimbursement-policy RAG assistant using documented policies, embeddings, SQLite vector search, keyword search, retrieval fusion and reranking.
- **Reimbursement system first:** Covered travel eligibility, hotel and meal limits, receipts, GST invoices, approvals, transport and reimbursement calculations.
- **Multi-turn conversation:** Added context storage for follow-ups, clarifying questions, itinerary details, corrections and continued employee threads.
- **Full cost accounting:** Instrumented LLM inference, embeddings, retrieval, reranking, context processing, knowledge-base ingestion and infrastructure allocations with per-query ledger details.
- **Cost optimization:** Added model routing, semantic caching, compact context, optimized retrieval, token reduction and local deterministic calculators, with Baseline versus RECKON comparison.
- **Quality maintained:** Added policy-grounded citations, guardrails, refusal checks, regression tests, quality evaluation and a quality report alongside savings evidence.
- **Working prototype:** Delivered a public landing page, user dashboard and supervisor review dashboard on Vercel.
- **Transparent cost breakdown:** Added per-stage cost tables, cumulative ledger views, cache-hit metrics, latency and token reporting.
- **Cost savings evidence:** Added dual-run comparisons and reproducible benchmark/evaluation coverage against the unoptimized baseline.
- **Security guardrails:** Blocked policy overrides, private employee-data requests and suspicious outputs; added review alerts for supervisors.
- **Scalability and transparency:** Used delta policy ingestion, scoped caching, shared policy storage, serverless deployment configuration and documented remaining persistence limitations.
