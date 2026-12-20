# Funded Startups Jobs RAG

A retrieval pipeline (the "R" in RAG) that finds relevant jobs at recently funded UK startups,
plus a benchmark that measures which retrieval techniques actually earn their place.

Ask in plain English, for example *"senior backend roles at startups funded in the last 90 days,
transaction processing or reliability work, remote or hybrid in Leeds or Manchester"*, and get
back:

- ranked vacancies, with the original job-description passages that explain each match
- a link to apply on the employer's own board
- a separate citation for the funding round
- a trace of every retrieval stage

A proof of concept. It runs entirely locally, and **no API keys are needed.**

## In short

**Techniques used**

- **Structure-aware chunking** with contextual headers: adverts are split by section, and each
  passage is indexed with its job title and section heading. The original text and its position
  are kept for citations.
- **Metadata filtering in SQL** before retrieval: funding window, location and board freshness
  are hard rules, and every excluded job gets a reason.
- **Query expansion:** a few rewordings of the request, from a deterministic rule set.
- **Hybrid retrieval:** BM25 for exact terms plus dense embeddings (bge-small in pgvector) for
  meaning.
- **Reciprocal Rank Fusion** to merge the ranked lists.
- **Cross-encoder reranking** (MiniLM) of the top 30 passages.
- **Cited results:** each job shows the exact sentences that matched, plus the funding source.

**How it was built and evaluated**

1. Wrote a synthetic dataset of 24 job adverts with [traps built in on purpose](#data-and-provenance).
2. Labelled 31 test queries by hand (relevance graded 0 to 3) before comparing anything, and kept
   5 separate dev queries for tuning.
3. Built the pipeline one stage at a time. Each stage can be switched on or off as a search mode.
4. Benchmarked six setups, from a simple keyword-matching baseline to the full pipeline:
   Recall@10, nDCG@10, MRR and latency.
5. Turned the benchmark into a test (the eval gate), so a change that makes search worse fails.
6. Added live data: two investor RSS feeds and the startups' own Ashby job boards.

**What the numbers said** ([details](#benchmark))

- BM25 + dense with fusion gave the best quality for the cost.
- Dense search on its own scored below the keyword baseline.
- Query expansion made things slightly worse on unseen queries (nDCG@10 0.950 → 0.933).
- The reranker fixed one query nothing else could, but its overall gain was within noise, at
  about 30× the latency.

**Try it:** `docker compose up -d --build`, open <http://localhost:8000> and run the example
request, then open **Replay** to watch each job move through every stage. Details below.

![Replay: one request through every retrieval stage, scored against its labels](docs/images/replay.png)

<details>
<summary>The search page</summary>

![Search: result cards with quoted passages, funding citation and status badges](docs/images/search.png)

</details>

## Quick start

Requirements: Docker with Compose, about 1 GB free memory for the API container, and network
access on the first start (to download two pinned models, ~230 MB).

```bash
git clone <this repo> && cd funded-startups-jobs-rag
docker compose up -d --build      # migrates the DB, seeds the demo (idempotent), serves :8000
```

Open **<http://localhost:8000>**. The demo is already populated. After the first start the models
are cached in the `models` volume, and search needs no network.

### One reproducible demo query

The search page opens with this example request. The same search through the API:

```bash
curl -s localhost:8000/search -H 'content-type: application/json' -d '{
  "query": "Find senior backend roles at startups that announced funding in the last 90 days. I want transaction processing, event-driven systems, or reliability work. UK remote or hybrid in Leeds or Manchester.",
  "mode": "full"
}'
```

Expected on the fixed demo snapshot (as of 2026-11-30): **8 results, 16 excluded.**

| Rank | Job | Note |
| --- | --- | --- |
| 1 | Senior Backend Engineer, Brightwave | **The boilerplate trap.** Its company blurb repeats "transactions, event-driven, reliability"; the job itself is reporting APIs. Labelled not relevant. |
| 2 | Backend Engineer (Remote, UK), Tallyhive | Relevant. No provider publication date, so the card says "first observed". |
| 3 | Software Engineer, Ledger Platform, Ledgerloop | **The hidden-title match**, quoting "Reconcile transactions arriving from our Kafka event stream…" |
| 5 | Staff Engineer, Settlement Systems, Mossbank | Relevant. Location **unresolved**: the advert states none, so it is never shown as a match. |

The trace lists the 16 excluded jobs with their reasons: stale, closed, office-based in London,
outside the funding window, and others. `uv run python scripts/smoke.py` checks this end to end
through the HTTP API.

## What you can do

**Search (`/`):**
- Pick **Demo** (synthetic, fixed date) or **Live** (public sources, today).
- Pick a retrieval mode: **BM25**, **Dense**, **Hybrid (RRF)**, **Hybrid + expansion**,
  **Full (reranked)**, or **Compare all**.
- Each result card shows the quoted passages, the funding citation, the location and board-status
  badges, and any unresolved constraints.
- The collapsible trace shows the parsed request, every excluded job with its reasons, the query
  variants, every retrieval list, the fused scores, the reranker's changes, the original text of
  any passage, and per-stage timings.

**Replay (`/replay`):**
- Runs one request through all five stages, one after another.
- For the 36 labelled queries it shows each stage's quality scores and time.
- Click any job to see its rank at every stage, with a generated sentence explaining each move
  from the real ranks and scores.
- Also shows how nDCG is computed, and any two stages side by side.

**API:**

| Endpoint | Purpose |
| --- | --- |
| `POST /search` | `query`, `mode` (`bm25` default, `dense`, `hybrid`, `hybrid_expanded`, `full`), `dataset`, `include_unresolved` |
| `POST /replay` | `query` or `query_id` |
| `GET /datasets` | Published datasets |
| `GET /datasets/{id}/snapshot` | Snapshot details |
| `GET /live/status` | Last read of each live source, and open review items |
| `GET /eval/queries` | The labelled queries |
| `GET /health` | Health check |

**CLI** (`uv run python -m app.cli …`):

| Command | What it does |
| --- | --- |
| `seed` | Load the demo (idempotent) |
| `search "…" --mode full` | Search from the terminal |
| `benchmark` | Run the labelled benchmark |
| `refresh-live` | Read the live sources and publish the live dataset |
| `live-status` | Last read of each live source, and open review items |
| `verify-company` | Check and record a company-to-board mapping |
| `download-models` | Fetch the pinned models into the cache |

### Local development

```bash
docker compose up -d db
uv sync && uv run alembic upgrade head
uv run python -m app.cli seed
uv run uvicorn app.api:app --reload  # or use the CLI
uv run pytest                        # unit, integration and eval tests (see tests/README.md)
uv run pytest tests/quality_gate     # just the retrieval-quality gate
```

## Data and provenance

**Demo (`data/demo/corpus.json`, version demo-v2).**
- **Fully synthetic:** 15 invented companies, 15 rounds and 24 vacancies, all on reserved
  `.example` domains.
- **Fixed clock:** "last 90 days" means up to **2026-11-30**.
- **Traps built in on purpose.** Each one targets a specific way retrieval can go wrong:

  | Trap | Example | What it catches |
  | --- | --- | --- |
  | Strong match under an unexpected title | Ledgerloop, "Software Engineer, Ledger Platform" | Ranking on titles instead of what the job actually involves |
  | Keyword-stuffed boilerplate | Brightwave, Ferrous Labs | Matching on the company blurb instead of the role |
  | Look-alike company names | Ledgerloop / Ledgerline, Tallyhive / TallyHire | Confusing two companies on name queries |
  | Stale role | Quillpay | Showing roles whose board hasn't been checked recently |
  | Closed role | Kiln | Showing roles no longer on the official board |
  | Round outside the funding window | Northstack | Ignoring the "funded in the last N days" constraint |
  | Wrong city | Tallyhive (London) | Ignoring the location constraint |
  | No stated location | Mossbank | Presenting unknown metadata as a confirmed match |
  | No reliable publication date | Tallyhive (remote) | Claiming "published after the round" without evidence |
  | Graduate role mentioning the right languages | Pennant | Matching on a technology name alone |

- **Labelled queries:** 31 test queries and 5 dev queries in `data/demo/queries.json`, with
  grades and reasons for each job.

**Live (optional, needs network).** Funding rounds come from the Seedcamp and Balderton RSS
feeds. Jobs come from companies' own Ashby boards, read through Ashby's public posting API.

| Command | What it does |
| --- | --- |
| `uv run python -m app.cli refresh-live` | Read the sources and publish the `live` dataset |
| `uv run python -m app.cli live-status` | Last read of each source, and open review items |
| `docker compose --profile live up -d` | Also refresh every `LIVE_REFRESH_SECONDS` (default 6 h) |

The rules behind it:

- **Companies:** one is linked only if its official site links to that exact board
  (`data/live/companies.json` keeps the evidence). Anything uncertain goes to a review queue.
- **Closing roles:** a role is closed only after a complete board read. A failed fetch keeps the
  previous data, which shows as stale after 14 days.
- **Timing claims:** "Published after the round" needs a trustworthy provider date; otherwise the
  card says "first observed". A round's date never implies it caused a vacancy.
- **Isolation:** live data is its own dataset and uses today's date. The demo never touches the
  network.

How the sources were chosen, with the coverage numbers, is in
[docs/live-sources.md](docs/live-sources.md).

## Where things are

```text
app/
├── api.py, cli.py     entry points
├── ingest/            job HTML → text → passages → database   (seed, normalise, chunking)
├── live/              real data: investor RSS → Ashby boards
├── retrieval/         the engines: bm25, embeddings, rerank, snapshot
├── search/            parse → filter → expand → fuse → rerank → cards
├── evaluation/        metrics, benchmark, replay
└── static/            the two web pages
tests/
├── unit/              bm25, text, parse, ranking (no database)
├── integration/       search, live
└── quality_gate/      the eval gate, plus checks on its labels, metrics and harness
benchmarks/            baseline.json (the eval gate's floor) and results/
data/                  demo/ (synthetic corpus, labelled queries), live/ (reviewed sources)
```

Each folder's `__init__.py` explains its files. Diagrams of the components, data model and request
flow are in [docs/architecture.md](docs/architecture.md).

## How it works

### The steps of a search

1. **Parse** (`app/search/parse.py`, deterministic): the funding window, workplace type, cities and
   UK are strict constraints. Seniority and responsibilities stay in the *relevance text* used for
   ranking. The original request is kept in the trace.
2. **Filter** (`app/search/eligibility.py`): SQL selects by dataset, funding window on the
   dataset clock, board status `open` and last successful check within 14 days. Location is then
   checked against the provider's structured fields. Missing fields give `unresolved`, never `match`.
   Every excluded vacancy is listed in the trace with its reasons.
3. **Retrieve** over the same eligible passage set:
   - **BM25** (`app/retrieval/bm25.py`): Okapi BM25 (k1=1.2, b=0.75, non-negative IDF) held in process,
     with Snowball stemming of alphabetic tokens only. Corpus statistics come from the whole
     snapshot, so filters do not change term weights.
   - **Dense**: an exact cosine scan in pgvector (no ANN index).
4. **Expand** (`app/search/expand.py`, modes `hybrid_expanded` and `full`): up to 3 rephrasings
   from a documented rule set (`rules-v1`), each replacing one responsibility phrase and keeping
   the rest of the request, including identifiers, word for word. The original is always `q0`.
5. **Fuse** (`app/search/fusion.py`): Reciprocal Rank Fusion, `Σ 1/(60 + rank)` over every list,
   keeping which lists found each passage.
6. **Rerank** (`app/retrieval/rerank.py`, mode `full`): the cross-encoder scores the original request
   against the top 30 fused passages.
7. **Group**: a vacancy ranks by its best passage, with up to 2 excerpts per vacancy, each from a
   different section.

If expansion or reranking fails, search carries on without that stage and the trace marks it
unavailable.

### Models

| Role | Model | Revision | Notes |
| --- | --- | --- | --- |
| Embedding | `BAAI/bge-small-en-v1.5` (ONNX export from the model repo) | `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a` | 384 dims, CLS pooling, L2-normalised; query prefix `Represent this sentence for searching relevant passages: `, no document prefix |
| Reranker | `cross-encoder/ms-marco-MiniLM-L6-v2` (`onnx/model.onnx`, fp32) | `233902d25c440f23af6f7d6e94d2946bac0bee0a` | reads query and passage together, outputs one logit; max 512 tokens, passage truncated first; scores the passage's indexed text |

Both models run on ONNX Runtime on CPU, with no PyTorch. Files come from the Hugging Face Hub at
the pinned commit and are cached in `HF_HOME` (`/models` in Docker). The same `Embedder` embeds
passages at ingestion and queries at search time.

### Chunking and snapshots

- HTML is turned into text that keeps headings (`<h*>` and bold-only paragraphs) and the
  character span of every block.
- Descriptions of up to 220 tokens (`CHUNK_MAX_TOKENS`) stay whole. Longer ones are split by
  section, then by paragraph or sentence. Each passage is an exact span of the description, which
  gives quotable citations. The indexed text is `title + section heading + passage`.
- A vacancy gets a new revision only when its title or HTML changes, or the chunker or embedding
  model changes. Embeddings are reused when the indexed text and model revision match.
- All changes from one seed run commit in a single transaction that also bumps the corpus
  version and activates a new snapshot. The API builds its BM25 index for that version and
  swaps it in atomically. Both retrievers search only that snapshot's passage IDs, so one query
  never mixes old and new passages for the same job.

## Benchmark

```bash
uv run python -m app.cli benchmark   # 31 test queries × 6 setups; writes benchmarks/results/
```

**Method:**
- **Held fixed:** the demo snapshot (demo-v2), the as-of date, the filters, both model revisions,
  the expansion rules (`rules-v1`, deterministic; no LLM), candidate depth 50, rerank depth 30
  and top 10.
- **Labels:** the test queries were labelled from the adverts before any setup was compared.
- **Quality:** averaged over the 25 queries that have a relevant job (grade ≥ 2). The six
  queries with no relevant job are checked for leaks and empty results instead.
- **Latency:** each query and setup runs once to warm up, then 3 timed runs in-process (no HTTP),
  giving p50 and p95 over 93 runs.
- **Baseline:** "Title + keyword" scores 3 points per request word found in the job title and 1
  per word found in the description, with no word weighting.

**Results:** 2026-12-05, Apple M3, 8 cores, 8 GB, macOS 14, warm. The machine was under heavy
memory pressure, so absolute times are pessimistic.

| Setup | Recall@10 | nDCG@10 | MRR | Evidence found | Leaks | p50 ms | p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Title + keyword baseline | 0.980 | 0.912 | 0.910 | 20/20 | 0 | 31 | 66 |
| BM25 only | 0.980 | 0.943 | 0.953 | 20/20 | 0 | 7 | 32 |
| Dense only | 0.940 | 0.893 | 0.924 | 20/20 | 0 | 24 | 57 |
| Hybrid (RRF) | 0.960 | 0.950 | 0.970 | 20/20 | 0 | 24 | 59 |
| Hybrid + expansion | 0.960 | 0.933 | 0.950 | 20/20 | 0 | 33 | 110 |
| Full (reranked) | 0.980 | **0.952** | 0.960 | 20/20 | 0 | 748 | **1858** |

Structured facts, checked separately from ranking: the parsed filters matched the labels for
31/31 queries. No setup ever returned a must-exclude job, and the Cardiff query was empty in
every setup. The full per-query table is in
[benchmarks/results/test-latest.md](benchmarks/results/test-latest.md).

**The eval gate.** The benchmark also runs as a test, `tests/quality_gate/test_quality_gate.py`
(quality only, about 25 s), so a change can't quietly make search worse. It fails if:

- any setup leaks an excluded job, loses a required quote, returns results for the no-match
  query, or the parser produces the wrong filters
- Recall@10, nDCG@10 or MRR for any setup drops more than 0.02 below
  [benchmarks/baseline.json](benchmarks/baseline.json) (the numbers in the table above)
- a documented behaviour changes: the reranker's Kotlin recovery, or Ledgerline's only role
  falling out of the top two

It was checked by deliberately removing BM25 from fusion: four checks failed (Hybrid and
Hybrid + expansion, nDCG@10 and MRR). If a change *should* move the numbers, regenerate the floor
with `uv run python -m app.cli benchmark --repeats 0 --update-baseline` and commit the diff with a
reason.

**Findings:**
- **Most differences are within noise.** With 25 scored queries, one query changing moves the
  mean by about 0.015. Full, Hybrid and BM25 (0.952, 0.950, 0.943) can't be told apart here.
- **What the benchmark can tell apart:**
  - **Dense alone is weakest,** below even the naive baseline.
  - **BM25's word weighting beats raw keyword counting.**
  - **Expansion didn't help on the test set** (0.950 → 0.933). Its rules were written while
    looking at the dev example, which is why dev and test are kept separate.
- **Reranking recovers:** on `q-kotlin-low-latency`, dense put an embedded-firmware job first and
  the real match fourth. The cross-encoder restored it to #1 (nDCG@10 0.53 → 1.00).
- **Reranking adds noise:** on `q-ledgerline-roles`, it ranks *Ledgerloop's* frontend job above
  Ledgerline's only role, a look-alike-name error no other stage makes (1.00 → 0.63). On the
  example request it also returns the Brightwave boilerplate trap to #1.
- **The simple baseline wins sometimes,** e.g. `q-kafka-reconciliation` (0.96, against 0.94 for
  Full) and `q-terraform-kubernetes` (0.96, against 0.83 for BM25).
- **Cost:** Full's p95 is about 31 times Hybrid's, for +0.002 nDCG@10. The cross-encoder is nearly
  all of it (p95 1.47 s). **Use Hybrid (RRF) where latency matters.** The page keeps Full as its
  default because it fixes cases like Kotlin that nothing else does.

## Configuration

Every setting in `app/config.py` can be overridden by an environment variable or `.env`:
database URL, model ids and revisions, chunk size, BM25 parameters, candidate and rerank depth,
RRF k, expansion variants, staleness threshold, result limits. The full table is in
[docs/architecture.md](docs/architecture.md#configuration). `LIVE_REFRESH_SECONDS` sets the optional
refresher's interval.

## Limitations

- **Small, synthetic benchmark.** 24 jobs, 31 test queries and one labeller. Good for showing
  behaviour, too small to choose a production default with confidence.
- **Rule-based parsing and expansion.** The parser knows a fixed list of UK cities and simple
  phrasing for funding windows; seniority is a ranking preference, not a filter. Expansion is a
  13-rule deterministic set. An LLM-based expansion for live mode is **not built**.
- **No LLM answer summary.** Results are cited cards only.
- **Live coverage is narrow.**
  - Two investor feeds, one board provider (Ashby), and 8 verified companies at the time of
    writing.
  - The feeds lean towards London and European startups. Regional UK investors' companies rarely
    have public boards.
  - Company domains were drafted from public knowledge and are awaiting manual review. Sites that block
    automated requests (e.g. Wayve) can't be verified automatically, and we don't work around
    those blocks.
- **The provider's publication date is trusted only when it isn't later than our first
  sighting.** On the first sighting we can't check it.
- **CPU only.** The reranker adds 1–2 s on long real adverts; exact (not approximate) vector
  search is fine at this size, but not at scale.

## Documentation

| Document | Contents |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Components, data model, request flow, live refresh, configuration |
| [docs/live-sources.md](docs/live-sources.md) | Source coverage check, the rules for open, closed and stale roles, first real runs |
| [benchmarks/](benchmarks/) | The eval gate's baseline and raw benchmark output (JSON) and tables |
| [tests/README.md](tests/README.md) | What each test folder checks, and how to run it |

## License

MIT. See [LICENSE](LICENSE).
