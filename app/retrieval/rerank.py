"""Pinned local cross-encoder reranker, run with ONNX Runtime (no PyTorch).

cross-encoder/ms-marco-MiniLM-L6-v2 at a fixed Hugging Face commit. Unlike the embedding model,
it reads the query and a passage *together* as one input ("[CLS] query [SEP] passage [SEP]")
and outputs a single relevance logit. Higher is more relevant. Scores are only comparable
within one query, so we use them for ordering and never as an absolute threshold.
"""

from __future__ import annotations

import threading
from functools import lru_cache

import numpy as np
import onnxruntime
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

from app.config import Settings, get_settings


class Reranker:
    def __init__(self, settings: Settings):
        self.model_id = settings.rerank_model_id
        self.revision = settings.rerank_model_revision
        download_args = dict(repo_id=self.model_id, revision=self.revision, cache_dir=settings.model_cache_dir)
        self.tokenizer = Tokenizer.from_file(hf_hub_download(filename="tokenizer.json", **download_args))
        # Long passages are cut from the end; the query is short, so it always fits.
        self.tokenizer.enable_truncation(settings.rerank_max_tokens, strategy="only_second")
        self.tokenizer.enable_padding()
        session_options = onnxruntime.SessionOptions()
        session_options.intra_op_num_threads = 4
        self.session = onnxruntime.InferenceSession(
            hf_hub_download(filename=settings.rerank_onnx_file, **download_args),
            sess_options=session_options,
            providers=["CPUExecutionProvider"],
        )
        self._input_names = {model_input.name for model_input in self.session.get_inputs()}
        self._lock = threading.Lock()

    @property
    def revision_label(self) -> str:
        return f"{self.model_id}@{self.revision}"

    def score(self, query: str, passages: list[str], batch_size: int = 16) -> list[float]:
        """Return one relevance logit per passage, in the order given."""
        # Each (request, passage) pair is tokenised together and scored; higher is more relevant.
        # The lock makes concurrent searches take turns on the one model session.
        scores: list[float] = []
        for start in range(0, len(passages), batch_size):
            encoded = self.tokenizer.encode_batch([(query, passage) for passage in passages[start : start + batch_size]])
            feed = {
                "input_ids": np.array([item.ids for item in encoded], dtype=np.int64),
                "attention_mask": np.array([item.attention_mask for item in encoded], dtype=np.int64),
                "token_type_ids": np.array([item.type_ids for item in encoded], dtype=np.int64),
            }
            feed = {name: array for name, array in feed.items() if name in self._input_names}
            with self._lock:
                logits = self.session.run(None, feed)[0]
            scores.extend(float(logit) for logit in np.asarray(logits).reshape(-1))
        return scores


@lru_cache
def get_reranker() -> Reranker:
    return Reranker(get_settings())
