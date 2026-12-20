"""Pinned local embedding model, run with ONNX Runtime (no PyTorch).

BAAI/bge-small-en-v1.5 at a fixed Hugging Face commit. CLS pooling + L2 normalisation, as
the model card specifies. The same class embeds documents at ingestion and queries at search.
"""

from __future__ import annotations

import threading
from functools import lru_cache

import numpy as np
import onnxruntime
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

from app.config import Settings, get_settings


class Embedder:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.model_id = settings.embedding_model_id
        self.revision = settings.embedding_model_revision
        self.dim = settings.embedding_dim
        download_args = dict(repo_id=self.model_id, revision=self.revision, cache_dir=settings.model_cache_dir)
        self.tokenizer = Tokenizer.from_file(hf_hub_download(filename="tokenizer.json", **download_args))
        self.tokenizer.enable_truncation(settings.embedding_max_tokens)
        self.tokenizer.enable_padding()
        session_options = onnxruntime.SessionOptions()
        session_options.intra_op_num_threads = 4
        self.session = onnxruntime.InferenceSession(
            hf_hub_download(filename=settings.embedding_onnx_file, **download_args),
            sess_options=session_options,
            providers=["CPUExecutionProvider"],
        )
        self._input_names = {model_input.name for model_input in self.session.get_inputs()}
        self._lock = threading.Lock()

    @property
    def revision_label(self) -> str:
        return f"{self.model_id}@{self.revision}"

    def count_tokens(self, text: str) -> int:
        return len(self.tokenizer.encode(text, add_special_tokens=False).ids)

    def _embed(self, texts: list[str], batch_size: int = 16) -> np.ndarray:
        batches = []
        for start in range(0, len(texts), batch_size):
            encoded = self.tokenizer.encode_batch(texts[start : start + batch_size])
            feed = {
                "input_ids": np.array([item.ids for item in encoded], dtype=np.int64),
                "attention_mask": np.array([item.attention_mask for item in encoded], dtype=np.int64),
                "token_type_ids": np.array([item.type_ids for item in encoded], dtype=np.int64),
            }
            feed = {name: array for name, array in feed.items() if name in self._input_names}
            with self._lock:
                hidden = self.session.run(None, feed)[0]
            cls_vectors = hidden[:, 0, :]  # the [CLS] token's vector represents the whole text
            batches.append(cls_vectors / np.linalg.norm(cls_vectors, axis=1, keepdims=True))
        vectors = np.vstack(batches) if batches else np.zeros((0, self.dim), dtype=np.float32)
        assert vectors.shape[1] == self.dim, f"model returned {vectors.shape[1]} dims, expected {self.dim}"
        return vectors.astype(np.float32)

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return self._embed([self.settings.embedding_doc_prefix + text for text in texts])

    def embed_query(self, text: str) -> np.ndarray:
        return self._embed([self.settings.embedding_query_prefix + text])[0]

    # Documents are embedded at ingestion; queries on every dense search.
    def embed_queries(self, texts: list[str]) -> np.ndarray:
        return self._embed([self.settings.embedding_query_prefix + text for text in texts])


@lru_cache
def get_embedder() -> Embedder:
    return Embedder(get_settings())
