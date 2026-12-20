"""Getting data in: from a job advert's HTML to searchable passages in Postgres.

    normalise.py   Job HTML -> plain text that keeps headings and exact character positions.
    chunking.py    Text -> passages: short adverts stay whole, long ones split by section,
                   each prefixed with the job title and heading ("contextual header").
    seed.py        Load a dataset (demo fixture or live refresh) idempotently: companies, funding
                   events, vacancy revisions, passages and their embeddings; then publish a snapshot.

Used by `python -m app.cli seed` and by `app/live/refresh.py`.
"""
