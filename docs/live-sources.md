# Live sources: how they were chosen and how they behave

The connectors were chosen **after checking source coverage**. This page
records that check, the choice, and what the first real runs showed. All numbers were measured
on 2026-12-05 and will drift as the feeds move.

## 1. Coverage check

**Question:** for companies announced by UK investors, how many run a public job board, and on
which provider?

**Method:**
1. Probe candidate UK investors for an RSS feed, and read their robots.txt.
2. Take the round headlines from the first two pages of each working feed.
3. Look for a board on each of Ashby, Greenhouse and Lever, using the company name as the board
   slug.

Slug guessing can hit the wrong company. It was used only to measure coverage, never to build
mappings.

**Feeds found:**

| Investor | Feed | What it contains |
| --- | --- | --- |
| Seedcamp (London) | ✓ | Almost only portfolio rounds; companies from across Europe |
| Balderton (London) | ✓ | Portfolio rounds mixed with firm news; article pages sit behind a bot check |
| Mercia (regional UK) | ✓ | Small regional loans and rounds; headlines often hide the company ("AI-powered platform raises £2m") |
| Praetura (Manchester) | ✓ | Stopped in September 2025, after a merger |
| Northzone, LocalGlobe, Notion, Octopus, MMC and others | ✗ | No working feed |

**Boards found:**

| Source | Announcements naming a company | With a board found |
| --- | --- | --- |
| Balderton | 17 | 9: all Ashby, one also on Greenhouse |
| Seedcamp | 14 | 4: all Ashby, one also on Lever |
| Mercia | 10 | 0 |
| Praetura | 6 | 0 |

**Decision:**
- **Investor sources:** Seedcamp and Balderton.
- **Job board:** Ashby, which hosted 13 of the 15 boards found.
- **Trade-off:** the regional investors, which are closest to the example query's Leeds and Manchester
  example, announce companies that almost never have a public board. So the live data leans
  towards London and European startups, and we say so here rather than hide it.

## 2. From an announcement to a vacancy

1. **Feed item.** It is kept only if the headline has a raise verb; anything else is stored as
   `not_a_round`. Company, amount and stage are read from the headline, as stated.
2. **Company.** The name is matched against `data/live/companies.json`, the reviewed mapping
   file. A headline that doesn't start with a short name (more than four words, or a comma) is
   never guessed; it becomes a review item.
3. **Board verification.** A mapping counts only if the company's official site links to that
   exact Ashby board. `verify-company` fetches the homepage and common careers paths and records
   the URL where the link was found. On 2026-12-05:
   - **Verified (8):** Metaview, Fractile, Dash0, Conveo, Duvo, Escape, Flow Engineering, SE3.
   - **Not verified (2):**
     - Wayve: its site answers automated requests with HTTP 403, and we don't work around that.
     - Lovable: no link to the board was found on its site.
4. **Ashby board.** The whole board comes back in one response, so an HTTP 200 with a valid
   `jobs` list counts as a complete read. Only roles with a UK location (primary or secondary),
   or remote roles that state no country, are kept.
5. **Same round, several posts.** Posts about one company within 30 days become one funding
   event. The earliest post is the cited source; the others are listed as corroborating.

The official domains in `companies.json` were drafted from public knowledge and are marked
as awaiting manual review. The careers-link check is what makes them trustworthy, not
the proposal.

## 3. Rules for open, closed and stale roles

| Situation | What happens |
| --- | --- |
| Complete board read | Jobs seen are `open` and `last_seen_at` moves to now; open jobs missing from the board become `closed`, keeping their old `last_seen_at` |
| Failed read (timeout, 4xx, 5xx after retries, malformed JSON) | Nothing changes; jobs keep their old `last_seen_at` and are shown as stale after 14 days |
| Failed feed read | Stored announcements and funding events stay; boards are still polled |
| A job reappears | It reopens, and `first_seen_at` stays at the first sighting |
| Provider publication date | Stored as given. Trusted (`published_at_reliable`) only if it is not later than our own first observation; a later date usually means the posting was republished |
| No publication date | The card says "first observed", never "published" |

Retries cover timeouts, connection errors, 429 and 5xx: three attempts with exponential backoff
and jitter, honouring `Retry-After`. Other 4xx errors fail at once. Every attempt is a
`fetch_runs` row, and every body we receive is stored verbatim in `raw_documents`.

## 4. First real runs (2026-12-05)

| Run | Feeds | Companies matched | UK roles | Passages embedded | Time |
| --- | --- | --- | --- | --- | --- |
| 1st | Seedcamp 9 items, Balderton 15 (5 not rounds) | 4 (Conveo, Duvo, Fractile, SE3) | 33 (57 elsewhere dropped) | 291 | 36 s |
| 2nd, same day | unchanged | 4 | 33 seen, 0 new, 0 closed | 0 (nothing changed) | — |
| 3rd, reading 3 feed pages | 6 pages, 72 items | 8 (Metaview, Flow Engineering, Escape and Dash0 added) | 56 (23 new; Dash0 has no UK roles) | 149 (the 291 already embedded were untouched) | — |

What these runs showed:

- **Review queue: 15 open items after the first run.** Most are portfolio companies that have no reviewed mapping
  yet. One is a headline that doesn't start with a name.
- **Old rounds weren't matched at first.** In the first two runs, Metaview, Dash0, Escape and
  Flow Engineering were verified but not matched, because their rounds were older than the
  first page of each feed. Each feed now reads 3 pages (`pages` in `sources.json`), and on the
  third run all 8 verified companies matched. The review queue grew to 32, mostly portfolio
  companies that have no reviewed mapping yet.
- **Fractile's workplace type is unknown.** 16 of its 18 UK roles don't say whether they are
  on-site, hybrid or remote. A "London" request therefore shows them as **unresolved**, never as
  a match, which is the intended behaviour.
- **Live search is slower than the demo.** Warm, it took 2.1–2.6 s against the demo's 0.3 s, and
  the cross-encoder accounts for about 2 s of that. Real adverts are long, so the 30 reranked
  passages are near the 512-token limit, while the demo's are short. The machine was also
  swapping heavily during these runs.

## 5. Running it

```bash
uv run python -m app.cli refresh-live        # read the feeds and boards, publish the live dataset
uv run python -m app.cli live-status         # last read of each source, open review items
uv run python -m app.cli verify-company "Name" --domain example.com --board example
docker compose --profile live up -d          # optional: refresh every LIVE_REFRESH_SECONDS (default 6 h)
```

The demo never touches the network. Live data sits in its own `live` dataset and uses the
current date as its clock; pick **Live** on the search page to use it.
