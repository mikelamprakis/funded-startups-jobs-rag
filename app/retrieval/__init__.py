"""The retrieval engines that search/ combines. Each one is pinned and runs locally (no API keys).

    bm25.py         Okapi BM25 keyword scoring over an in-process index (exact words, weighted by rarity).
    embeddings.py   bge-small-en-v1.5 via ONNX: text -> 384-dim vector, for dense search (meaning).
    rerank.py       ms-marco-MiniLM cross-encoder via ONNX: reads query + passage together and scores them.
    snapshot.py     The active passage set per dataset with its BM25 index, swapped atomically on refresh,
                    so a search never mixes old and new passages.
"""
