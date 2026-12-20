# Architecture

## System overview

```mermaid
flowchart LR
    subgraph Browser
        UI["Search page<br/>app/static (HTML/CSS/JS)"]
    end

    subgraph API["api container (FastAPI, Python 3.12)"]
        R["Routes<br/>app/api.py"]
        S["Search pipeline<br/>app/search/*"]
        SS["Snapshot store<br/>app/retrieval/snapshot.py<br/>(in-process BM25)"]
        E["Embedder<br/>app/retrieval/embeddings.py<br/>bge-small ONNX"]
        X["Reranker<br/>app/retrieval/rerank.py<br/>MiniLM cross-encoder ONNX"]
        I["Ingestion / seed<br/>app/ingest/seed.py + app/ingest/*"]
    end

    subgraph DB["db container (PostgreSQL 17 + pgvector)"]
        T[("datasets · snapshots · companies<br/>funding_events · vacancies<br/>vacancy_revisions · passages(vector 384)")]
    end

    M[("models volume<br/>Hugging Face cache<br/>pinned revisions")]
    F["data/demo/corpus.json<br/>synthetic fixture"]

    UI -- "POST /search, GET /datasets/demo/snapshot" --> R
    R --> S
    S --> SS
    S --> E
    S --> X
    S -- "eligibility SQL, exact vector scan" --> T
    SS -- "load active snapshot" --> T
    F --> I
    I --> E
    I -- "one transaction per publish" --> T
    E -. "first run downloads" .-> M
    X -. "first run downloads" .-> M
```

Two containers run under Docker Compose:

- **`db`**: PostgreSQL 17 with pgvector.
- **`api`**: FastAPI. On start, `scripts/start.sh` runs `alembic upgrade head`, then
  `python -m app.cli seed`, then serves uvicorn on port 8000.

The pinned model files are cached in a named volume, so after the first start the app needs no
network and no API keys.

## Code layout

```text
app/
├── api.py, cli.py        entry points: HTTP API + pages, and the command line
├── config.py, db.py      settings (env-overridable) and the database connection
├── ingest/               data IN: HTML → text → passages → Postgres + embeddings
├── live/                 optional real data: investor RSS → verified Ashby boards
├── retrieval/            the engines: BM25, embedding model, cross-encoder, active snapshot
├── search/               answering a request: parse → filter → expand → retrieve → fuse → rerank
├── evaluation/           measuring it: metrics, benchmark, replay
└── static/               the search and replay pages (plain HTML/CSS/JS)
tests/
├── unit/                 pieces against hand-worked answers (no database)
├── integration/          the whole system, and live-refresh rules on a mocked network
└── quality_gate/         the eval gate, plus checks on its labels, metrics and harness
benchmarks/               baseline.json (the eval gate's floor) and results/ (every run)
data/                     demo/ (synthetic corpus + labelled queries), live/ (reviewed sources)
docs/                     this file, and how the live sources were chosen
migrations/, scripts/     Alembic migrations; container start, smoke test, SQL helpers
```

Every package's `__init__.py` lists its files and what each one does.

## Data model

```mermaid
erDiagram
    datasets ||--o{ snapshots : publishes
    datasets ||--o{ companies : contains
    companies ||--o{ funding_events : raised
    companies ||--o{ vacancies : advertises
    vacancies ||--o{ vacancy_revisions : "has versions"
    vacancies |o--|| vacancy_revisions : "current_revision_id"
    vacancy_revisions ||--o{ passages : "chunked into"
```

| Table | Key points |
| --- | --- |
| `datasets` | `demo` or `live`. `fixed_as_of` is the demo clock (NULL = now). `corpus_version` counter. |
| `snapshots` | One row per published corpus version. A partial unique index guarantees **one active row per dataset**. Records the as-of date, provenance, embedding model, revision and dimensions, and chunker revision. |
| `companies` | Stable ID, canonical name, official domain, aliases, UK location evidence (claim plus source URL), board provider, board ID and verified flag, plus a `needs_review` flag. |
| `funding_events` | Announcement date, stage and amount **as stated**, source title and URL, corroborating sources, observed time, raw text and provenance. |
| `vacancies` | Provider and board-scoped job ID (unique per dataset), source and apply URLs, location fields as stated, `published_at` plus a reliability flag, `first_seen_at` and `last_seen_at`, and `status`. |
| `vacancy_revisions` | Immutable. Keyed by `(vacancy, content_hash, index_config)`. Keeps the raw HTML and normalised text. |
| `passages` | Immutable per revision. Holds the section heading, section index, character span, original text (for quoting), indexed text (for search), content hash, `vector(384)` embedding and embedding revision. |

## Ingestion flow (`python -m app.cli seed`)

```mermaid
flowchart TD
    A[Load fixture JSON] --> B[Advisory lock on dataset]
    B --> C[Upsert dataset, companies, funding events]
    C --> D[For each vacancy: upsert metadata]
    D --> E{"hash(title + HTML) and index config<br/>same as current revision?"}
    E -- yes --> D
    E -- no --> F[Normalise HTML → text + spans]
    F --> G[Chunk by structure, prepend title + heading]
    G --> H{"Embedding exists for<br/>(content_hash, model revision)?"}
    H -- yes --> I[Reuse vector]
    H -- no --> J[Embed with pinned model]
    I --> K[Insert revision + passages, point vacancy at new revision]
    J --> K
    K --> D
    D -- all done --> L{Anything changed?}
    L -- no --> N[Commit: no new snapshot]
    L -- yes --> M[Bump corpus_version, deactivate old snapshot, insert new active snapshot]
    M --> O[Commit everything in ONE transaction]
```

How the ingestion rules work:

- **Idempotent:** a rerun with identical input changes nothing and creates no snapshot.
- **Re-embed only when needed:** a new revision is created when the title, HTML, chunker or
  embedding model changes. Its passages reuse any vector whose indexed text and model revision
  match.
- **Atomic publish:** new revisions, the corpus version bump and the snapshot switch commit
  together. A reader sees the old corpus or the new one, never a mix.

### Chunking rules

1. A description whose indexed form fits in `CHUNK_MAX_TOKENS` (default 220, counted with the
   embedding tokenizer) becomes **one passage**.
2. Otherwise it is split **by section**. Within a section, consecutive paragraphs and list items
   are packed up to the limit, and a single over-long block is split at sentence boundaries.
3. Every passage is a **contiguous span** of the normalised description, so `original_text` can be
   quoted exactly. The indexed text is `title + "\n" + heading + "\n" + passage`.

## Snapshots and consistency

When the API looks up the active snapshot (`SnapshotStore.get`), it compares the in-memory corpus
version with the active row in the database:

- **Versions match:** the cached snapshot is used.
- **Versions differ:**
  1. Under a lock, it reads the snapshot row and the passages of every vacancy's current revision
     in one `REPEATABLE READ` transaction.
  2. It builds the BM25 index over exactly those passages.
  3. It swaps the reference.

Queries already running keep the snapshot object they started with. Both retrievers only ever
search the snapshot's passage IDs, so one query can never combine old and new passages for the
same job.

## Search flow (`POST /search`)

```mermaid
sequenceDiagram
    participant U as Search page
    participant A as FastAPI
    participant P as Parser
    participant Q as PostgreSQL
    participant B as BM25 (in-process)
    participant E as Embedder
    participant R as Cross-encoder

    U->>A: query, mode, include_unresolved
    A->>A: snapshot = store.get(dataset)  (as_of = fixed demo date or today)
    A->>P: parse_query(original)
    P-->>A: funding window, location constraint, seniority prefs, relevance_text
    A->>Q: eligibility SQL (dataset, window on dataset clock, open, fresh, observed)
    Q-->>A: all vacancies + flags + latest in-window funding event
    A->>A: location rules → match / unresolved / mismatch; build exclusion reasons
    A->>A: eligible passage IDs = snapshot passages ∩ eligible vacancies
    opt mode = hybrid_expanded or full
        A->>A: expand(relevance_text) → q0 (original) + up to 3 rule-based variants
    end
    par BM25 on the request thread
        A->>B: search(variant, depth, eligible IDs) for each variant
    and dense on a worker thread
        A->>E: embed_queries(prefix + variant) in one batch
        A->>Q: exact cosine scan per variant WHERE id = ANY(eligible)
    end
    opt mode = hybrid, hybrid_expanded or full
        A->>A: RRF over every list: Σ 1/(60 + rank), keep provenance
    end
    opt mode = full
        A->>R: score(original request, indexed text) for the top 30 fused passages
    end
    A->>Q: fetch passage text + spans for every passage in the trace
    A->>A: group by vacancy (rank = best passage, ≤2 excerpts from different sections)
    A-->>U: result cards + trace (parsed, filters, excluded, variants, lists, fusion, rerank, final, passages, timings)
```

### 1. Parse (`app/search/parse.py`)

The parser is deterministic and splits the request into strict constraints and preferences.

| Kind | Examples | Used for |
| --- | --- | --- |
| Strict constraint | "last 90 days", "remote", "hybrid", "on-site", UK cities, "UK" | Filtering |
| Preference | responsibilities, technologies, seniority words | Ranking (left in `relevance_text`) |

`relevance_text` is the request with the constraint phrases removed. For example, *"Find senior
backend roles. I want transaction processing, event-driven systems, or reliability work."* The
original request is always kept in the trace.

### 2. Eligibility (`app/search/eligibility.py`)

SQL computes these flags against the **dataset clock**:

- the latest funding event inside the window and on or before the as-of date
- `status = open`
- `last_seen_at` within `STALE_AFTER_DAYS` (14) of the as-of date
- first seen by the as-of date

Location is then evaluated from the provider's structured fields:

- A remote role must be open to the UK (country `GB`).
- A hybrid or on-site role must be in one of the requested cities.
- A missing field gives **unresolved**, never match.
- Unresolved jobs are included and flagged by default, or excluded when
  `include_unresolved=false`.

Every excluded vacancy is returned in the trace with its reasons.

### 3. Retrieve

- **BM25** (`app/retrieval/bm25.py`):
  - Okapi scoring with `k1 = 1.2`, `b = 0.75` and IDF `ln(1 + (N − df + 0.5)/(df + 0.5))`.
  - Tokens are lowercased. Snowball stemming applies to alphabetic words only, so `node.js` and
    `c++` stay intact.
  - Corpus statistics come from the **whole snapshot**, so filters never change term weights.
- **Dense:**
  - The query is embedded as `"Represent this sentence for searching relevant passages: " + text`;
    documents get no prefix.
  - pgvector runs an exact cosine scan (`<=>`, no ANN index) restricted to eligible passage IDs.
  - Ties are broken by passage ID so results are deterministic.

### 4. Expand (`app/search/expand.py`)

- Used in the `hybrid_expanded` and `full` modes. Implementation `rules-v1`: a hand-written table
  of common ways to describe kinds of work (transaction processing, event-driven, reliability,
  payments, settlement, data engineering, infrastructure and so on), each with one alternative
  phrasing.
- A variant is the relevance text with one matched phrase replaced, so everything else, including
  identifiers such as `Kafka` or `node.js`, is kept word for word. Constraints were already
  removed by the parser and are enforced in SQL, so expansion cannot change them.
- `q0` is always the original. At most `EXPANSION_MAX_VARIANTS` (3) more, deduplicated.
  Responsibility rules come before job-family words (backend, frontend, mobile); within a tier,
  phrases are taken in the order they appear.
- If expansion fails, search continues with `q0` and the trace records `status: unavailable`.

### 5. Fuse (`app/search/fusion.py`)

- Reciprocal Rank Fusion over every list (`bm25:q0`, `dense:q0`, `bm25:q1`, …): each passage
  scores `Σ 1/(k + rank)` with one-based ranks and `k = RRF_K` (60). Only ranks are used, so BM25
  and cosine scores, which are on different scales, never need normalising.
- Each fused passage keeps its contributions (list, rank and share of the score), shown in the
  trace and on cards as "Found by". Ties break by passage ID.

### 6. Rerank (`app/retrieval/rerank.py`)

- Used in the `full` mode. The cross-encoder reads the **original request** and a passage's
  **indexed text** (title + heading + passage) as one input and returns a logit.
- Only the top `RERANK_DEPTH` (30) fused passages are scored, which bounds CPU time; any below
  that keep their fused order after the reranked ones.
- Logits are only compared within one query and are never used as a threshold.
- If the model cannot load or run, results keep the fused order and the trace records
  `status: unavailable`.

### 7. Group and present (`app/search/service.py`)

- Walk the final passage order. A vacancy's rank is the rank of its best passage. It shows up to
  `MAX_EXCERPTS_PER_VACANCY` (2) excerpts, each from a different section of the advert, so they
  support different requirements. One vacancy is one card, so a long listing cannot fill the
  results.
- Each card has:
  - title and company, with apply and listing URLs
  - excerpts, each with passage ID, revision, heading, character span, final rank, score and
    stage (`bm25`, `dense`, `rrf` or `rerank`), plus the fused rank and "found by" lists where
    they apply
  - the funding citation and corroborating sources
  - location evidence and constraint status
  - board status, last successful check and a stale flag
  - unresolved constraints
- A **timing statement** follows strict wording rules:
  - "Published after the round" only when the publication date is reliable.
  - Otherwise "No reliable publication date. First observed… after/before the round".
- Every response carries the notice that funding timing alone does not show that the round caused
  the vacancy.

## Replay (`POST /replay`, page `/replay`)

1. Look the request up in `data/demo/queries.json`, by `query_id` or by exact text (case and
   spacing ignored).
2. Run `search()` in each mode, one after another, so each time is the mode's own: `bm25`,
   `dense`, `hybrid`, `hybrid_expanded`, `full`. Each mode is compared with the one it builds on
   (hybrid with both BM25 and dense).
3. For a labelled request, score each mode with `app/evaluation/metrics.py`.
4. For every job in any result list, build one sentence per stage from that run's trace:
   - BM25 and dense: its best passage's rank and score
   - hybrid: the RRF sum, term by term
   - hybrid + expansion: the reworded request that ranked it highest, compared with the original
   - full: the cross-encoder's score and the fused-to-reranked move

   Nothing is written by hand, so the sentences stay true for any request.
5. Return the stages, the jobs (with grades if labelled), the journeys and the five full search
   responses, which feed the side-by-side view.

## Models

| Role | Model | Revision | Runtime |
| --- | --- | --- | --- |
| Embedding | `BAAI/bge-small-en-v1.5` (`onnx/model.onnx`) | `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a` | ONNX Runtime on CPU; 384 dims, CLS pooling, L2-normalised, max 512 tokens |
| Reranker | `cross-encoder/ms-marco-MiniLM-L6-v2` (`onnx/model.onnx`, fp32, ~92 MB) | `233902d25c440f23af6f7d6e94d2946bac0bee0a` | ONNX Runtime on CPU; query + passage pair, max 512 tokens (passage truncated), one logit |

Files are fetched with `huggingface_hub` at the pinned commit into `HF_HOME` (`/models` in
Docker). The same `Embedder` instance embeds passages at ingestion and queries at search time.
The snapshot row records the model ID, revision and dimensions.

## Configuration

Every field in `app/config.py` can be set as an environment variable (upper-case name) or in
`.env`. The main ones:

| Variable | Default | Effect |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+psycopg://f2h:f2h@localhost:5433/f2h` | DB connection (Compose overrides to `db:5432`) |
| `CHUNK_MAX_TOKENS` | 220 | Chunk size. Changing it creates new revisions and reuses unchanged embeddings. |
| `BM25_K1`, `BM25_B` | 1.2, 0.75 | BM25 parameters |
| `CANDIDATE_DEPTH` | 50 | Candidates kept per retrieval list |
| `MAX_RESULTS`, `MAX_EXCERPTS_PER_VACANCY` | 10, 2 | Result shaping |
| `STALE_AFTER_DAYS` | 14 | Board freshness threshold |
| `EMBEDDING_MODEL_ID`, `EMBEDDING_MODEL_REVISION` | see Models | Pinned embedding model |
| `RERANK_MODEL_ID`, `RERANK_MODEL_REVISION` | see Models | Pinned cross-encoder |
| `RERANK_DEPTH` | 30 | Fused passages scored by the cross-encoder |
| `EXPANSION_MAX_VARIANTS` | 3 | Variants added to the original query |
| `RRF_K` | 60 | RRF constant |

## Benchmark (`python -m app.cli benchmark`)

`app/evaluation/benchmark.py` runs each labelled query through the title-and-keyword baseline and the five
search modes, over the frozen demo snapshot, in-process. It scores each ranking with
`app/evaluation/metrics.py`, checks the parsed filters against the labels separately, and times a
warm-up run plus N repeats. It writes a JSON file of every ranking and a Markdown table to
`benchmarks/results/`. Method and results are in the README.

**Eval gate.** `tests/quality_gate/test_quality_gate.py` runs the same benchmark as a test
(quality only, about 25 s) against `benchmarks/baseline.json`. What makes it fail is listed in
the README.

## Live refresh (`python -m app.cli refresh-live`)

```mermaid
flowchart LR
  F[Investor RSS feeds<br/>Seedcamp, Balderton] -->|fetch with retries<br/>raw body kept| A[announcements]
  A -->|name matches companies.json<br/>and board verified| M[matched]
  A -->|unknown, unclear or unverified| R[review_items]
  M --> B[Ashby board per company]
  B -->|complete read| C[reconcile: open, closed, reopened]
  B -->|failed read| K[keep previous rows<br/>they turn stale]
  M --> E[merge posts about one round<br/>into a funding event]
  C --> S["seed(): revisions, embeddings,<br/>atomic snapshot of dataset 'live'"]
  E --> S
```

Fetching commits as it goes (`fetch_runs`, `raw_documents`, `announcements`, `review_items`), so
the audit trail survives a failure later on. Publishing is one transaction through the same
`seed()` the demo uses, so revisions, embedding reuse and the atomic snapshot swap work exactly
as described above. The `live` dataset has no fixed date, so its searches use the current date.
The rules for open, closed and stale roles, and the source choice, are in
[live-sources.md](live-sources.md).

## Not built (possible extensions)

- LLM query expansion for live mode, and an LLM answer summary limited to cited evidence.
- Parent-child retrieval and contextual compression experiments.
- Greenhouse and Lever connectors (the coverage check found Ashby hosts most boards).
- An approximate vector index, which is only needed well beyond this corpus size.
