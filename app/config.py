"""Runtime configuration. Every value can be overridden with an environment variable."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://f2h:f2h@localhost:5433/f2h"

    # Pinned embedding model (ONNX export shipped in the upstream repo).
    embedding_model_id: str = "BAAI/bge-small-en-v1.5"
    embedding_model_revision: str = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
    embedding_onnx_file: str = "onnx/model.onnx"
    embedding_dim: int = 384
    embedding_max_tokens: int = 512
    # bge v1.5 recommends this instruction for short queries; documents get no prefix.
    embedding_query_prefix: str = "Represent this sentence for searching relevant passages: "
    embedding_doc_prefix: str = ""
    model_cache_dir: str | None = None  # defaults to the Hugging Face cache (HF_HOME)

    # Chunking: descriptions at or under the limit stay whole.
    chunk_max_tokens: int = 220

    # BM25 (Okapi) parameters.
    bm25_k1: float = 1.2
    bm25_b: float = 0.75

    # Pinned cross-encoder reranker (ONNX export shipped in the upstream repo).
    rerank_model_id: str = "cross-encoder/ms-marco-MiniLM-L6-v2"
    rerank_model_revision: str = "233902d25c440f23af6f7d6e94d2946bac0bee0a"
    rerank_onnx_file: str = "onnx/model.onnx"
    rerank_max_tokens: int = 512
    rerank_depth: int = 30  # top fused passages scored by the cross-encoder (bounds CPU time)

    # Query expansion (demo mode: deterministic rules in app/search/expand.py).
    expansion_max_variants: int = 3  # variants in addition to the original query

    # Reciprocal Rank Fusion: score = sum over lists of 1 / (k + rank), ranks start at 1.
    rrf_k: int = 60

    # Retrieval.
    candidate_depth: int = 50  # per-list candidates kept
    max_results: int = 10
    max_excerpts_per_vacancy: int = 2

    # A role whose last successful board check is older than this is "stale".
    stale_after_days: int = 14

    default_dataset: str = "demo"


@lru_cache
def get_settings() -> Settings:
    return Settings()
