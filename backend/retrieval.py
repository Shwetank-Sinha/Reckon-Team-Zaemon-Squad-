"""Hybrid retrieval combining dense cosine similarity and SQLite FTS5 BM25 via RRF."""

from __future__ import annotations

import contextlib
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

import numpy as np
from google import genai

try:
    from backend.config import (
        DB_PATH,
        EMBEDDING_DIM,
        RRF_K,
        TOPIC_CONTINUITY_BOOST,
    )
    from backend.ingest import (
        embed_text,
        get_connection,
        get_genai_client,
    )
    from backend.policy import section_number
except ImportError:
    from config import (
        DB_PATH,
        EMBEDDING_DIM,
        RRF_K,
        TOPIC_CONTINUITY_BOOST,
    )
    from ingest import (
        embed_text,
        get_connection,
        get_genai_client,
    )
    from policy import section_number


def _sanitize_fts_query(query: str) -> str:
    """Normalize comma-formatted numbers and join terms with OR for safe FTS5 MATCH queries."""
    normalized = re.sub(r"(?<=\d),(?=\d)", "", query.lower())
    tokens = list(dict.fromkeys(re.findall(r"[a-z0-9]+", normalized)))
    return " OR ".join(tokens)


def _dense_ranks(
    query_vec: np.ndarray, rows: list[sqlite3.Row]
) -> dict[str, tuple[int, float]]:
    """Compute exact cosine similarity via matrix multiplication on L2-normalized vectors."""
    if not rows:
        return {}
    matrix = np.vstack(
        [np.frombuffer(row["embedding"], dtype=np.float32) for row in rows]
    )
    if matrix.shape[1] != EMBEDDING_DIM or query_vec.shape[0] != EMBEDDING_DIM:
        raise ValueError(
            f"Expected {EMBEDDING_DIM}-dim vectors, got matrix={matrix.shape[1]}, query={query_vec.shape[0]}."
        )
    scores = matrix @ query_vec
    order = np.argsort(-scores)
    return {
        rows[int(idx)]["section_id"]: (rank, float(scores[int(idx)]))
        for rank, idx in enumerate(order, start=1)
    }


def _bm25_ranks(
    conn: sqlite3.Connection, fts_query: str
) -> dict[str, tuple[int, float]]:
    """Query SQLite FTS5 using BM25 (more negative score = stronger keyword match)."""
    if not fts_query:
        return {}
    cursor = conn.execute(
        """
        SELECT section_id, bm25(chunks_fts) AS bm25_score
        FROM chunks_fts
        WHERE chunks_fts MATCH ?
        ORDER BY bm25_score ASC
        """,
        (fts_query,),
    )
    return {
        row["section_id"]: (rank, float(row["bm25_score"]))
        for rank, row in enumerate(cursor.fetchall(), start=1)
    }


def hybrid_search(
    query: str,
    active_topic: str | None = None,
    top_k: int = 3,
    rrf_k: int = RRF_K,
    topic_boost: float = TOPIC_CONTINUITY_BOOST,
    db_path: Path = DB_PATH,
    client: genai.Client | None = None,
    query_vec: np.ndarray | None = None,
    section_hints: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Run dense + FTS5 BM25 hybrid retrieval with RRF and active-topic continuity boost."""
    start = time.perf_counter()

    if not query or not query.strip() or top_k <= 0 or not db_path.exists():
        return {
            "query": query,
            "active_topic": active_topic,
            "elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
            "results": [],
        }

    with contextlib.closing(get_connection(db_path)) as conn:
        table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'"
        ).fetchone()
        if not table_exists:
            return {
                "query": query,
                "active_topic": active_topic,
                "elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
                "results": [],
            }

        rows = conn.execute(
            "SELECT section_id, topic, content, embedding FROM chunks"
        ).fetchall()
        if not rows:
            return {
                "query": query,
                "active_topic": active_topic,
                "elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
                "results": [],
            }

        if query_vec is None:
            if client is None:
                client = get_genai_client()
            query_vec = embed_text(client, query.strip())

        dense = _dense_ranks(query_vec, rows)
        bm25 = _bm25_ranks(conn, _sanitize_fts_query(query))

    normalized_active = active_topic.strip().lower() if active_topic else None
    scored_results: list[dict[str, Any]] = []

    for row in rows:
        section_id = row["section_id"]
        topic = row["topic"]
        dense_rank, dense_score = dense[section_id]
        bm25_entry = bm25.get(section_id)
        bm25_rank = bm25_entry[0] if bm25_entry else None
        bm25_score = bm25_entry[1] if bm25_entry else None

        rrf_score = 1.0 / (rrf_k + dense_rank)
        if bm25_rank is not None:
            rrf_score += 1.0 / (rrf_k + bm25_rank)

        applied_boost = (
            topic_boost
            if normalized_active and topic.strip().lower() == normalized_active
            else 0.0
        )
        # A single expense can depend on multiple subsections (e.g. city +
        # tariff + approval). Rank these ahead of incidental lexical matches.
        rule_boost = 2.0 / (rrf_k + 1) if section_number(row["content"]) in section_hints else 0.0
        final_score = rrf_score + applied_boost + rule_boost

        scored_results.append(
            {
                "section_id": section_id,
                "topic": topic,
                "content": row["content"],
                "score": round(final_score, 6),
                "rrf_score": round(rrf_score, 6),
                "dense_score": round(dense_score, 6),
                "dense_rank": dense_rank,
                "bm25_score": round(bm25_score, 6) if bm25_score is not None else None,
                "bm25_rank": bm25_rank,
                "continuity_boost": applied_boost,
                "rule_boost": rule_boost,
            }
        )

    scored_results.sort(
        key=lambda item: (-item["score"], -item["dense_score"], item["section_id"])
    )

    return {
        "query": query,
        "active_topic": active_topic,
        "elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
        "results": scored_results[:top_k],
    }


if __name__ == "__main__":
    import json
    import sys

    sample_query = " ".join(sys.argv[1:]) or "Bengaluru hotel reimbursement cap"
    print(json.dumps(hybrid_search(sample_query), indent=2, ensure_ascii=False))
