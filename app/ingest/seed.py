"""Idempotent loading of a dataset fixture: companies, funding events, vacancies, passages.

Reruns are no-ops unless content changed. A vacancy gets a new revision only when its
title/HTML or the index configuration (chunker, embedding model) changes; embeddings are
reused for any passage whose indexed text and embedding revision are unchanged. All new
revisions, the corpus version bump and the new active snapshot commit in one transaction,
so a reader sees either the old corpus or the new one, never a mix.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.retrieval.embeddings import Embedder, get_embedder
from app.ingest.chunking import chunk_document, chunker_revision
from app.ingest.normalise import normalise_html

log = logging.getLogger(__name__)

DEMO_FIXTURE = Path(__file__).resolve().parents[2] / "data" / "demo" / "corpus.json"


def _timestamp(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _vector_literal(vector) -> str:
    return "[" + ",".join(f"{value:.7f}" for value in vector) + "]"


def source_hash(title: str, html: str) -> str:
    return hashlib.sha256(json.dumps([title, html]).encode()).hexdigest()


def passage_id(vacancy_id: str, revision_key: str, ordinal: int) -> str:
    return "psg_" + hashlib.sha256(f"{vacancy_id}|{revision_key}|{ordinal}".encode()).hexdigest()[:20]


def seed(db: Session, fixture: dict, embedder: Embedder | None = None) -> dict:
    settings = get_settings()
    embedder = embedder or get_embedder()
    dataset = fixture["dataset"]
    dataset_id = dataset["id"]
    chunker_rev = chunker_revision(settings.chunk_max_tokens)
    index_config = f"{chunker_rev}|{embedder.revision_label}"
    provenance = dataset["provenance"]["label"]

    # Serialise concurrent seeders for the same dataset.
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:d))"), {"d": dataset_id})
    db.execute(
        text(
            """INSERT INTO datasets (id, kind, description, fixed_as_of)
               VALUES (:id, :kind, :description, :as_of)
               ON CONFLICT (id) DO UPDATE SET description = EXCLUDED.description,
                                              fixed_as_of = EXCLUDED.fixed_as_of"""
        ),
        {"id": dataset_id, "kind": dataset["kind"], "description": dataset["description"],
         "as_of": date.fromisoformat(dataset["fixed_as_of"]) if dataset.get("fixed_as_of") else None},
    )

    for company in fixture["companies"]:
        db.execute(
            text(
                """INSERT INTO companies (id, dataset_id, canonical_name, official_domain, aliases,
                       uk_location_evidence, board_provider, board_id, board_verified)
                   VALUES (:id, :ds, :name, :domain, :aliases, CAST(:evidence AS jsonb),
                           :provider, :board, :verified)
                   ON CONFLICT (id) DO UPDATE SET canonical_name = EXCLUDED.canonical_name,
                       official_domain = EXCLUDED.official_domain, aliases = EXCLUDED.aliases,
                       uk_location_evidence = EXCLUDED.uk_location_evidence,
                       board_provider = EXCLUDED.board_provider, board_id = EXCLUDED.board_id,
                       board_verified = EXCLUDED.board_verified"""
            ),
            {
             "id": company["id"],
             "ds": dataset_id,
             "name": company["canonical_name"],
             "domain": company["official_domain"],
             "aliases": company["aliases"],
             "evidence": json.dumps(company["uk_location_evidence"]),
             "provider": company["board_provider"],
             "board": company["board_id"],
             "verified": company["board_verified"]
            },
        )
    for event in fixture["funding_events"]:
        db.execute(
            text(
                """INSERT INTO funding_events (id, dataset_id, company_id, announced_on, stage, amount_text,
                       source_title, source_url, corroborating, observed_at, raw_text, provenance)
                   VALUES (:id, :ds, :company, :announced, :stage, :amount, :title, :url,
                           CAST(:corr AS jsonb), :observed, :raw, :prov)
                   ON CONFLICT (id) DO UPDATE SET announced_on = EXCLUDED.announced_on,
                       stage = EXCLUDED.stage, amount_text = EXCLUDED.amount_text,
                       source_title = EXCLUDED.source_title, source_url = EXCLUDED.source_url,
                       corroborating = EXCLUDED.corroborating, raw_text = EXCLUDED.raw_text"""
            ),
            {"id": event["id"], "ds": dataset_id, "company": event["company_id"],
             "announced": date.fromisoformat(event["announced_on"]), "stage": event["stage"],
             "amount": event.get("amount_text"), "title": event["source_title"], "url": event["source_url"],
             "corr": json.dumps(event["corroborating"]), "observed": _timestamp(event["observed_at"]),
             "raw": event["raw_text"], "prov": provenance},
        )

    version = db.execute(
        text("SELECT corpus_version FROM datasets WHERE id = :d FOR UPDATE"), {"d": dataset_id}
    ).scalar_one()
    next_version = version + 1
    changed: list[str] = []
    embedded = reused = 0

    for vacancy in fixture["vacancies"]:
        db.execute(
            text(
                """INSERT INTO vacancies (id, dataset_id, company_id, provider, provider_job_id, source_url,
                       apply_url, title, location_text, workplace_type, cities, country, published_at,
                       published_at_reliable, first_seen_at, last_seen_at, status)
                   VALUES (:id, :ds, :company, :provider, :job, :source, :apply, :title, :loc, :wp,
                           :cities, :country, :pub, :pub_ok, :first, :last, :status)
                   ON CONFLICT (id) DO UPDATE SET source_url = EXCLUDED.source_url,
                       apply_url = EXCLUDED.apply_url, title = EXCLUDED.title,
                       location_text = EXCLUDED.location_text, workplace_type = EXCLUDED.workplace_type,
                       cities = EXCLUDED.cities, country = EXCLUDED.country,
                       published_at = EXCLUDED.published_at,
                       published_at_reliable = EXCLUDED.published_at_reliable,
                       first_seen_at = LEAST(vacancies.first_seen_at, EXCLUDED.first_seen_at),
                       last_seen_at = GREATEST(vacancies.last_seen_at, EXCLUDED.last_seen_at),
                       status = EXCLUDED.status"""
            ),
            {"id": vacancy["id"], "ds": dataset_id, "company": vacancy["company_id"], "provider": vacancy["provider"],
             "job": vacancy["provider_job_id"], "source": vacancy["source_url"], "apply": vacancy["apply_url"],
             "title": vacancy["title"], "loc": vacancy["location_text"], "wp": vacancy["workplace_type"],
             "cities": vacancy["cities"], "country": vacancy["country"], "pub": _timestamp(vacancy["published_at"]),
             "pub_ok": vacancy["published_at_reliable"], "first": _timestamp(vacancy["first_seen_at"]),
             "last": _timestamp(vacancy["last_seen_at"]), "status": vacancy["status"]},
        )
        content_hash = source_hash(vacancy["title"], vacancy["html"])
        current = db.execute(
            text(
                """SELECT r.content_hash, r.index_config FROM vacancies vac
                   JOIN vacancy_revisions r ON r.id = vac.current_revision_id WHERE vac.id = :id"""
            ),
            {"id": vacancy["id"]},
        ).first()
        if current and current.content_hash == content_hash and current.index_config == index_config:
            continue

        doc = normalise_html(vacancy["html"])
        chunks = chunk_document(doc, vacancy["title"], embedder.count_tokens, settings.chunk_max_tokens)
        revision_id = db.execute(
            text(
                """INSERT INTO vacancy_revisions (vacancy_id, content_hash, index_config, raw_html,
                       description_text, fetched_at, corpus_version)
                   VALUES (:v, :h, :cfg, :html, :desc, :fetched, :cv)
                   ON CONFLICT (vacancy_id, content_hash, index_config)
                   DO UPDATE SET corpus_version = EXCLUDED.corpus_version
                   RETURNING id"""
            ),
            {"v": vacancy["id"], "h": content_hash, "cfg": index_config, "html": vacancy["html"], "desc": doc.text,
             "fetched": _timestamp(vacancy["last_seen_at"]), "cv": next_version},
        ).scalar_one()

        # Reuse embeddings for unchanged indexed text under the same embedding revision.
        existing = {
            row.content_hash: row.emb
            for row in db.execute(
                text(
                    """SELECT DISTINCT ON (content_hash) content_hash, embedding::text AS emb
                       FROM passages WHERE content_hash = ANY(:hs) AND embedding_revision = :er"""
                ),
                {"hs": [chunk.content_hash for chunk in chunks], "er": embedder.revision_label},
            )
        }
        to_embed = [chunk for chunk in chunks if chunk.content_hash not in existing]
        if to_embed:
            for chunk, vector in zip(to_embed, embedder.embed_documents([chunk.indexed_text for chunk in to_embed])):
                existing[chunk.content_hash] = _vector_literal(vector)
        embedded += len(to_embed)
        reused += len(chunks) - len(to_embed)

        revision_key = f"{content_hash}|{index_config}"
        for chunk in chunks:
            db.execute(
                text(
                    """INSERT INTO passages (id, vacancy_id, revision_id, ordinal, section_heading,
                           section_index, char_start, char_end, original_text, indexed_text,
                           content_hash, token_count, embedding, embedding_revision)
                       VALUES (:id, :v, :r, :o, :heading, :si, :cs, :ce, :orig, :idx, :h, :tc,
                               CAST(:emb AS vector), :er)
                       ON CONFLICT (id) DO NOTHING"""
                ),
                {"id": passage_id(vacancy["id"], revision_key, chunk.ordinal), "v": vacancy["id"], "r": revision_id,
                 "o": chunk.ordinal, "heading": chunk.section_heading, "si": chunk.section_index,
                 "cs": chunk.char_start, "ce": chunk.char_end, "orig": chunk.original_text, "idx": chunk.indexed_text,
                 "h": chunk.content_hash, "tc": chunk.token_count, "emb": existing[chunk.content_hash],
                 "er": embedder.revision_label},
            )
        db.execute(
            text("UPDATE vacancies SET current_revision_id = :r WHERE id = :v"), {"r": revision_id, "v": vacancy["id"]}
        )
        changed.append(vacancy["id"])

    has_snapshot = db.execute(
        text("SELECT 1 FROM snapshots WHERE dataset_id = :d AND is_active"), {"d": dataset_id}
    ).first()
    if changed or not has_snapshot:
        passage_count = db.execute(
            text(
                """SELECT count(*) FROM passages p JOIN vacancies v
                   ON v.current_revision_id = p.revision_id WHERE v.dataset_id = :d"""
            ),
            {"d": dataset_id},
        ).scalar_one()
        db.execute(text("UPDATE datasets SET corpus_version = :cv WHERE id = :d"), {"cv": next_version, "d": dataset_id})
        db.execute(text("UPDATE snapshots SET is_active = false WHERE dataset_id = :d AND is_active"), {"d": dataset_id})
        db.execute(
            text(
                """INSERT INTO snapshots (dataset_id, corpus_version, as_of_date, provenance, embedding_model,
                       embedding_revision, embedding_dim, chunker_revision, passage_count, is_active)
                   VALUES (:d, :cv, :as_of, CAST(:prov AS jsonb), :em, :er, :dim, :cr, :n, true)"""
            ),
            {"d": dataset_id, "cv": next_version,
             "as_of": date.fromisoformat(dataset["fixed_as_of"]) if dataset.get("fixed_as_of") else None,
             "prov": json.dumps(dataset["provenance"]), "em": embedder.model_id, "er": embedder.revision,
             "dim": embedder.dim, "cr": chunker_rev, "n": passage_count},
        )
        version = next_version
    summary = {"dataset": dataset_id, "corpus_version": version, "vacancies_reindexed": changed,
               "passages_embedded": embedded, "passages_reused": reused}
    log.info("seed %s", summary)
    return summary


def load_fixture(path: Path = DEMO_FIXTURE) -> dict:
    return json.loads(path.read_text())
