from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.config import get_settings
from app.db import engine
from app.retrieval.embeddings import get_embedder
from app.evaluation.metrics import load_queries
from app.evaluation.replay import replay
from app.retrieval.rerank import get_reranker
from app.search.service import Mode, search
from app.retrieval.snapshot import SnapshotNotFound, store

STATIC = Path(__file__).parent / "static"

@asynccontextmanager
async def lifespan(_: FastAPI):
    # Runs once before the server accepts requests (start.sh has already migrated and seeded).
    # Loads both models and builds the demo BM25 index so the first search isn't slow.
    get_embedder().embed_query("warm up")
    get_reranker().score("warm up", ["warm up"])
    try:
        store.get(get_settings().default_dataset)
    except SnapshotNotFound:
        pass  # not seeded yet; the first search will report it
    yield


app = FastAPI(title="Funded Startups Jobs RAG", version="0.3.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/replay", include_in_schema=False)
def replay_page() -> FileResponse:
    return FileResponse(STATIC / "replay.html")


class SearchRequest(BaseModel):
    query: str = Field(min_length=3, max_length=2000)
    dataset: str | None = None
    mode: Mode = "bm25"
    depth: int | None = Field(default=None, ge=1, le=500)
    limit: int | None = Field(default=None, ge=1, le=50)
    include_unresolved: bool = True


@app.get("/health")
def health() -> dict:
    with engine().connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.get("/datasets")
def datasets() -> list[dict]:
    """Every dataset with a published snapshot, for the search page's dataset switch."""
    with engine().connect() as conn:
        dataset_ids = [row[0] for row in conn.execute(text(
            "SELECT d.id FROM datasets d JOIN snapshots s ON s.dataset_id = d.id AND s.is_active "
            "WHERE d.id IN ('demo', 'live') ORDER BY d.id"))]
    available = []
    for dataset_id in dataset_ids:
        snapshot = store.get(dataset_id)
        available.append({"dataset": dataset_id, "as_of": snapshot.as_of.isoformat(),
                          "clock": "fixed demo snapshot date" if snapshot.fixed_as_of else "current time",
                          "corpus_version": snapshot.corpus_version,
                          "passages": snapshot.meta.get("passage_count")})
    return available


@app.get("/live/status")
def live_status() -> dict:
    """The latest read of each live source (feeds and boards) and the open review items."""
    from app.live.refresh import status

    return status()


@app.get("/datasets/{dataset_id}/snapshot")
def snapshot(dataset_id: str) -> dict:
    try:
        snapshot = store.get(dataset_id)
    except SnapshotNotFound as e:
        raise HTTPException(404, str(e))
    return {"dataset": dataset_id, "as_of": snapshot.as_of.isoformat(), **snapshot.meta}


@app.post("/search")
def search_endpoint(request: SearchRequest) -> dict:
    # The body is already validated against SearchRequest (422 if malformed).
    try:
        return search(request.query, request.dataset, request.mode, request.depth, request.limit, request.include_unresolved)
    except SnapshotNotFound as e:
        raise HTTPException(404, str(e))


class ReplayRequest(BaseModel):
    query: str | None = Field(default=None, min_length=3, max_length=2000)
    query_id: str | None = None
    include_unresolved: bool = True


@app.get("/eval/queries")
def eval_queries() -> list[dict]:
    """Labelled queries (data/demo/queries.json), for the replay page's picker."""
    return [{key: labelled[key] for key in ("id", "split", "query", "categories", "labelled_after_results")}
            for labelled in load_queries()]


@app.post("/replay")
def replay_endpoint(request: ReplayRequest) -> dict:
    # Runs search() once per mode and explains how the ranking changed between them.
    if not request.query and not request.query_id:
        raise HTTPException(422, "give a query or a query_id")
    if request.query_id and not any(labelled["id"] == request.query_id for labelled in load_queries()):
        raise HTTPException(404, f"unknown labelled query {request.query_id!r}")
    try:
        return replay(request.query or "", request.include_unresolved, request.query_id)
    except SnapshotNotFound as e:
        raise HTTPException(404, str(e))
