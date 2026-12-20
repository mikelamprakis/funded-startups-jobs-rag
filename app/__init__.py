"""Funded Startups Jobs RAG: find relevant jobs at recently funded UK startups, with cited evidence.

Code map (follow a request from top to bottom):

    api.py, cli.py     Entry points: the HTTP API + web pages, and the command line.
    config.py, db.py   Settings (all overridable by env vars) and the database connection.

    ingest/            Getting data IN: job HTML -> text -> passages -> database + embeddings.
    live/              Optional real data: investor RSS feeds -> verified Ashby job boards.
    retrieval/         The engines: BM25 index, embedding model, cross-encoder, active snapshot.
    search/            Answering a request: parse -> filter -> expand -> retrieve -> fuse -> rerank.
    evaluation/        Measuring it: metrics, the labelled benchmark, and the replay view.
    static/            The two web pages (search and replay); plain HTML, CSS and JS.
"""
