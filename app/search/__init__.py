"""Answering a request, stage by stage. `service.search()` runs the whole pipeline:

    parse.py         1. Split the request into strict filters (funding window, places, remote/hybrid)
                        and the text to rank on (responsibilities, technologies, seniority).
    eligibility.py   2. SQL picks the jobs that pass the filters and records why each other job was excluded.
    expand.py        3. A few rewordings of the request (deterministic rules, "rules-v1").
    (retrieval/)     4. BM25 and dense search for every wording, over the same eligible passages.
    fusion.py        5. Reciprocal Rank Fusion merges all the ranked lists into one.
    service.py       6. Cross-encoder rerank, group passages by job, build the cards and the full trace.

The mode chosen in the UI decides which stages run: bm25 | dense | hybrid | hybrid_expanded | full.
"""
