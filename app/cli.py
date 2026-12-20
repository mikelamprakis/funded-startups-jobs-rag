"""Command line entry points.

    python -m app.cli seed                 # idempotent demo seed (migrations must be applied)
    python -m app.cli search "query" --mode full   # bm25|dense|hybrid|hybrid_expanded|full
    python -m app.cli download-models      # fetch the pinned model files into the cache
    python -m app.cli refresh-live         # read investor feeds + Ashby boards, publish the live dataset
    python -m app.cli live-status          # last read of each live source, open review items
    python -m app.cli verify-company NAME --domain D --board B   # check and record a company mapping
    python -m app.cli benchmark [--split test] [--repeats 3]      # labelled benchmark over the demo
    python -m app.cli benchmark --repeats 0 --update-baseline    # refresh the eval gate's quality floor
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from app.db import session
from app.retrieval.embeddings import get_embedder
from app.ingest.seed import DEMO_FIXTURE, load_fixture, seed


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="app.cli")
    commands = parser.add_subparsers(dest="cmd", required=True)
    seed_cmd = commands.add_parser("seed")
    seed_cmd.add_argument("--fixture", type=Path, default=DEMO_FIXTURE)
    search_cmd = commands.add_parser("search")
    search_cmd.add_argument("query")
    search_cmd.add_argument("--mode", choices=["bm25", "dense", "hybrid", "hybrid_expanded", "full"], default="full")
    search_cmd.add_argument("--dataset", default=None)
    search_cmd.add_argument("--json", action="store_true", help="print the full response including the trace")
    commands.add_parser("download-models")
    commands.add_parser("refresh-live")
    commands.add_parser("live-status")
    benchmark_cmd = commands.add_parser("benchmark")
    benchmark_cmd.add_argument("--split", choices=["test", "dev"], default="test")
    benchmark_cmd.add_argument("--repeats", type=int, default=3, help="timed runs per query and mode, after one warm-up (0 = quality only)")
    benchmark_cmd.add_argument("--update-baseline", action="store_true",
                    help="also write benchmarks/baseline.json, the floor the eval gate test enforces")
    verify_cmd = commands.add_parser("verify-company")
    verify_cmd.add_argument("name")
    verify_cmd.add_argument("--domain", required=True, help="official domain, e.g. example.com")
    verify_cmd.add_argument("--board", required=True, help="Ashby board slug, as in jobs.ashbyhq.com/<board>")
    verify_cmd.add_argument("--alias", action="append", default=[])
    verify_cmd.add_argument("--careers-url", default=None)
    args = parser.parse_args()

    if args.cmd == "seed":
        with session() as db:
            print(json.dumps(seed(db, load_fixture(args.fixture)), indent=2))
    elif args.cmd == "download-models":
        from app.retrieval.rerank import get_reranker

        embedder = get_embedder()
        print(f"ready: {embedder.revision_label} ({embedder.dim} dims)")
        print(f"ready: {get_reranker().revision_label} (cross-encoder)")
    elif args.cmd == "benchmark":
        import sys

        from app.evaluation.benchmark import benchmark, save, save_baseline, to_markdown
        from app.retrieval.rerank import get_reranker

        get_embedder().embed_query("warm up")
        get_reranker().score("warm up", ["warm up"])
        run = benchmark(args.split, args.repeats, progress=lambda message: print(message, file=sys.stderr, flush=True))
        json_path, markdown_path = save(run)
        print(to_markdown(run))
        print(f"saved {json_path} and {markdown_path}", file=sys.stderr)
        if args.update_baseline:
            print(f"wrote {save_baseline(run)}: review the diff and commit it with a reason", file=sys.stderr)
    elif args.cmd == "refresh-live":
        from app.live.http import make_client
        from app.live.refresh import refresh

        with make_client() as client:
            print(json.dumps(refresh(client), indent=2, default=str))
    elif args.cmd == "live-status":
        from app.live.refresh import status

        print(json.dumps(status(), indent=2, default=str))
    elif args.cmd == "verify-company":
        from app.live.http import make_client
        from app.live.resolve import LIVE_DIR, verify_board

        with make_client() as client:
            check = verify_board(client, args.domain, "ashby", args.board, args.careers_url)
        path = LIVE_DIR / "companies.json"
        data = json.loads(path.read_text())
        entry = {"id": "live_" + args.board, "canonical_name": args.name, "aliases": args.alias, "official_domain": args.domain,
                 "careers_url": check["evidence"][0]["source_url"] if check["verified"] else args.careers_url,
                 "board_provider": "ashby", "board_id": args.board, "board_verified": check["verified"],
                 "board_evidence": check["evidence"], "uk_location_evidence": [],
                 "review": "added with verify-company; domain supplied by the operator"}
        if not check["verified"]:
            entry["verification_note"] = "; ".join(f"{attempt['url']}: {attempt['result']}" for attempt in check["tried"])[:400]
        data["companies"] = [company for company in data["companies"] if company["id"] != entry["id"]] + [entry]
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        print(json.dumps({"verified": check["verified"], "evidence": check["evidence"], "tried": check["tried"]}, indent=2))
    elif args.cmd == "search":
        from app.search.service import search

        response = search(args.query, args.dataset, args.mode)
        if args.json:
            print(json.dumps(response, indent=2, default=str))
            return
        print(f"as of {response['as_of']} ({response['clock']}) · mode {response['mode']} · relevance query: "
              f"{response['trace']['parsed']['relevance_text']!r}")
        for card in response["results"]:
            print(f"\n{card['rank']}. {card['title']} — {card['company']['name']}  [{card['location']['constraint_status']}]")
            print(f"   apply: {card['apply_url']}")
            print(f"   funding: {card['funding']['source_title']} ({card['funding']['announced_on']}) {card['funding']['source_url']}")
            for excerpt in card["excerpts"]:
                print(f"   > [{excerpt['stage']} #{excerpt['rank']}] {excerpt['section_heading'] or '(whole description)'}: {excerpt['text'][:160]}")
        print("\nexcluded:")
        for job in response["trace"]["excluded"]:
            print(f"   - {job['title']} ({job['company']}): {'; '.join(job['reasons'])}")


if __name__ == "__main__":
    main()
