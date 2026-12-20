"""Optional live data, kept in its own `live` dataset (the demo never touches the network).

    http.py      Polite fetching: retries with backoff, honours Retry-After, never retries a 404.
    feeds.py     Investor RSS feeds (Seedcamp, Balderton) -> funding-round announcements.
    resolve.py   Announcement -> company, only via the reviewed list in data/live/companies.json,
                 whose official website must link to its job board.
    ashby.py     Read a company's Ashby board through the public posting API; keep UK roles.
    refresh.py   The whole refresh: fetch, merge rounds, reconcile open/closed roles, publish.

Run with `python -m app.cli refresh-live`. Rules and coverage: docs/live-sources.md.
"""
