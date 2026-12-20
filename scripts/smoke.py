"""Smoke test through the normal entry point: the running HTTP API (e.g. `docker compose up`).

    uv run python scripts/smoke.py [--base-url http://localhost:8000]

Exits non-zero if the expected funded role or its source passage is missing, or if any
record that must be excluded shows up.
"""

import argparse
import sys

import httpx

QUERY = (
    "Find senior backend roles at startups that announced funding in the last 90 days. I want "
    "transaction processing, event-driven systems, or reliability work. UK remote or hybrid in "
    "Leeds or Manchester."
)
EXPECTED = "vac_ledgerloop_ledger_platform"
EXPECTED_PASSAGE = "Reconcile transactions arriving from our Kafka event stream"
MUST_EXCLUDE = ["vac_quillpay_platform", "vac_northstack_txn", "vac_kiln_event_pipeline",
                "vac_tallyhive_payments_london"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8000")
    base = parser.parse_args().base_url
    failures = []
    with httpx.Client(base_url=base, timeout=60) as client:
        client.get("/health").raise_for_status()
        snapshot = client.get("/datasets/demo/snapshot").json()
        print(f"snapshot v{snapshot['corpus_version']} as of {snapshot['as_of']} · {snapshot['passage_count']} passages · "
              f"{snapshot['embedding_model']}@{snapshot['embedding_revision'][:8]}")
        for mode in ("bm25", "dense", "hybrid", "hybrid_expanded", "full"):
            body = client.post("/search", json={"query": QUERY, "mode": mode}).json()
            ids = [card["vacancy_id"] for card in body["results"]]
            hit = next((card for card in body["results"] if card["vacancy_id"] == EXPECTED), None)
            ok_passage = hit and any(EXPECTED_PASSAGE in excerpt["text"] for excerpt in hit["excerpts"])
            leaked = [vacancy_id for vacancy_id in MUST_EXCLUDE if vacancy_id in ids]
            print(f"[{mode}] {len(ids)} results; expected role rank "
                  f"{hit['rank'] if hit else '-'}; passage {'ok' if ok_passage else 'MISSING'}; "
                  f"leaked exclusions {leaked or 'none'}; {body['trace']['timings_ms']['total']} ms")
            if not hit or not ok_passage:
                failures.append(f"{mode}: expected role/passage missing")
            if leaked:
                failures.append(f"{mode}: excluded records returned: {leaked}")
    if failures:
        print("SMOKE FAILED:", *failures, sep="\n  ")
        return 1
    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
