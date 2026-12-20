"""Active corpus snapshots, held in process.

A snapshot pins the passage set of one corpus version: the passages of every vacancy's
current revision at publish time, plus a BM25 index built over exactly those passages.
Both BM25 and dense retrieval are restricted to the snapshot's passage IDs, so a query can
never mix passages from two revisions of the same job. When the database publishes a new
corpus version, the next query builds a new snapshot and swaps the reference atomically;
queries already running keep the snapshot object they started with.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from sqlalchemy import text

from app.retrieval.bm25 import BM25Index
from app.config import get_settings
from app.db import engine


class SnapshotNotFound(LookupError):
    """The dataset has no published snapshot (not seeded yet, or an unknown dataset id)."""


@dataclass(frozen=True)
class Snapshot:
    dataset_id: str
    snapshot_id: int
    corpus_version: int
    fixed_as_of: date | None
    meta: dict
    passage_vacancy: dict[str, str]  # passage id -> vacancy id
    vacancy_revision: dict[str, int]  # vacancy id -> pinned revision id
    bm25: BM25Index = field(repr=False)
    indexed_text: dict[str, str] = field(default_factory=dict, repr=False)  # read by the reranker

    @property
    def as_of(self) -> date:
        """Demo searches use the fixed snapshot date; live searches use the current time."""
        return self.fixed_as_of or datetime.now(timezone.utc).date()


class SnapshotStore:
    def __init__(self) -> None:
        self._snapshots: dict[str, Snapshot] = {}
        self._lock = threading.Lock()

    def _active_version(self, dataset_id: str) -> int | None:
        with engine().connect() as conn:
            return conn.execute(
                text("SELECT corpus_version FROM snapshots WHERE dataset_id = :d AND is_active"),
                {"d": dataset_id},
            ).scalar()

    def get(self, dataset_id: str) -> Snapshot:
        # Fast path: one tiny query for the active corpus version; if we already hold it, reuse it.
        # Slow path (first search of a dataset, or after a seed / live refresh published a new
        # version): rebuild the BM25 index under a lock, then swap the reference, so
        # searches already running keep using the old snapshot until they finish.
        current = self._snapshots.get(dataset_id)
        active = self._active_version(dataset_id)
        if active is None:
            raise SnapshotNotFound(f"dataset '{dataset_id}' has no published snapshot; run the seed command")
        if current and current.corpus_version == active:
            return current
        with self._lock:
            current = self._snapshots.get(dataset_id)
            if current and current.corpus_version == self._active_version(dataset_id):
                return current
            snapshot = self._build(dataset_id)
            self._snapshots[dataset_id] = snapshot  # atomic reference swap
            return snapshot

    def _build(self, dataset_id: str) -> Snapshot:
        settings = get_settings()
        # One consistent read of the snapshot row and its passages.
        with engine().connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            row = conn.execute(
                text(
                    """SELECT sn.id, sn.corpus_version, sn.as_of_date, sn.provenance, sn.embedding_model,
                              sn.embedding_revision, sn.embedding_dim, sn.chunker_revision,
                              sn.passage_count, sn.created_at, d.fixed_as_of
                       FROM snapshots sn JOIN datasets d ON d.id = sn.dataset_id
                       WHERE sn.dataset_id = :d AND sn.is_active"""
                ),
                {"d": dataset_id},
            ).one()
            passage_rows = conn.execute(
                text(
                    """SELECT p.id, p.vacancy_id, p.revision_id, p.indexed_text
                       FROM passages p JOIN vacancies v ON v.current_revision_id = p.revision_id
                       WHERE v.dataset_id = :d ORDER BY p.id"""
                ),
                {"d": dataset_id},
            ).all()
            conn.rollback()
        meta = {
            "snapshot_id": row.id,
            "corpus_version": row.corpus_version,
            "as_of_date": row.as_of_date.isoformat() if row.as_of_date else None,
            "provenance": row.provenance,
            "embedding_model": row.embedding_model,
            "embedding_revision": row.embedding_revision,
            "embedding_dim": row.embedding_dim,
            "chunker_revision": row.chunker_revision,
            "passage_count": len(passage_rows),
            "bm25": {"k1": settings.bm25_k1, "b": settings.bm25_b, "implementation": "okapi-bm25 in-process (app/retrieval/bm25.py)"},
            "published_at": row.created_at.isoformat(),
        }
        return Snapshot(
            dataset_id=dataset_id,
            snapshot_id=row.id,
            corpus_version=row.corpus_version,
            fixed_as_of=row.fixed_as_of,
            meta=meta,
            passage_vacancy={passage.id: passage.vacancy_id for passage in passage_rows},
            vacancy_revision={passage.vacancy_id: passage.revision_id for passage in passage_rows},
            bm25=BM25Index({passage.id: passage.indexed_text for passage in passage_rows}, k1=settings.bm25_k1, b=settings.bm25_b),
            indexed_text={passage.id: passage.indexed_text for passage in passage_rows},
        )


store = SnapshotStore()
