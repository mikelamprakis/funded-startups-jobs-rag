# Benchmark: test split, 31 queries

Run 2026-12-05T16:45:09+00:00 · 128.4 s · 3 timed repeats per query and mode · warm
Hardware: Apple M3 · 8 cores · 8.0 GB RAM · macOS-14.2-arm64-arm-64bit
Frozen: demo-v2 (corpus v2, 27 passages), as of 2026-11-30, expansion rules-v1 (deterministic, demo mode; no LLM)
Structured facts: parsed filters matched the labels for 31/31 queries

Quality is averaged over the 25 queries that have a relevant job.

| Mode | Recall@10 | nDCG@10 | nDCG@5 | P@3 | MRR | Evidence found | Queries with leaks | Empty as expected | p50 ms | p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Title + keyword baseline | 0.980 | 0.912 | 0.887 | 0.386 | 0.910 | 20/20 | 0 | 1/1 | 31.0 | 66.1 |
| BM25 only | 0.980 | 0.943 | 0.933 | 0.413 | 0.953 | 20/20 | 0 | 1/1 | 7.3 | 32.4 |
| Dense only | 0.940 | 0.893 | 0.878 | 0.386 | 0.924 | 20/20 | 0 | 1/1 | 24.3 | 56.5 |
| Hybrid (RRF) | 0.960 | 0.950 | 0.943 | 0.400 | 0.970 | 20/20 | 0 | 1/1 | 24.0 | 59.4 |
| Hybrid + expansion | 0.960 | 0.933 | 0.925 | 0.400 | 0.950 | 20/20 | 0 | 1/1 | 33.4 | 110.2 |
| Full (reranked) | 0.980 | 0.952 | 0.944 | 0.413 | 0.960 | 20/20 | 0 | 1/1 | 748.2 | 1857.6 |

p95 per stage (ms):

- BM25 only: expand 0.0, filter_sql 12.6, group_and_cards 10.9, parse 0.4, retrieve 0.6, retrieve_bm25 0.6, snapshot 7.4
- Dense only: expand 0.0, filter_sql 10.4, group_and_cards 11.3, parse 0.3, retrieve 32.9, retrieve_dense 32.8, snapshot 11.0
- Hybrid (RRF): expand 0.0, filter_sql 11.3, fuse 0.2, group_and_cards 12.9, parse 0.7, retrieve 30.5, retrieve_bm25 0.5, retrieve_dense 30.3, snapshot 12.9
- Hybrid + expansion: expand 0.1, filter_sql 15.1, fuse 0.2, group_and_cards 11.8, parse 0.3, retrieve 80.9, retrieve_bm25 1.1, retrieve_dense 71.2, snapshot 5.9
- Full (reranked): expand 0.3, filter_sql 24.5, fuse 0.3, group_and_cards 80.9, parse 1.6, rerank 1467.8, retrieve 306.2, retrieve_bm25 4.7, retrieve_dense 305.2, snapshot 23.0

## Per query (nDCG@10; — means no relevant job exists)

| Query | Title + keyword baseline | BM25 only | Dense only | Hybrid (RRF) | Hybrid + expansion | Full (reranked) |
| --- | --- | --- | --- | --- | --- | --- |
| q-kafka-reconciliation | 0.96 | 0.95 | 0.76 | 0.83 | 0.85 | 0.94 |
| q-terraform-kubernetes | 0.96 | 0.83 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-dbt-airflow | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-dbt-airflow-90-days | — | — | — | — | — | — |
| q-tallyhive-backend | 0.34 | 0.39 | 0.50 | 0.79 | 0.50 | 0.79 |
| q-ledgerline-roles | 0.36 | 1.00 | 1.00 | 1.00 | 1.00 | 0.63 |
| q-ml-deep-learning | 0.92 | 0.97 | 0.96 | 0.97 | 0.96 | 0.92 |
| q-django-internal-tools | 1.00 | 1.00 | 0.79 | 0.92 | 0.92 | 1.00 |
| q-ios-swiftui | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-ios-swiftui-remote | — | — | — | — | — | — |
| q-event-sourcing-go | 1.00 | 1.00 | 0.92 | 0.97 | 0.97 | 1.00 |
| q-realtime-fraud | 1.00 | 1.00 | 0.97 | 1.00 | 1.00 | 0.97 |
| q-senior-payments-london | 1.00 | 0.94 | 0.81 | 1.00 | 0.86 | 0.98 |
| q-graduate-engineer | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-staff-settlement | 0.99 | 0.97 | 0.93 | 0.99 | 0.98 | 0.99 |
| q-sre-slos | 0.93 | 0.93 | 0.83 | 0.84 | 0.84 | 0.92 |
| q-sre-manchester-hybrid | 0.52 | 0.64 | 0.71 | 1.00 | 1.00 | 0.71 |
| q-security-soc2 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-frontend-leeds | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-frontend-leeds-90-days | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-fullstack-6-months | 0.98 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-card-processing-year | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-card-processing-90-days | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-telemetry-pipeline | 0.29 | 0.00 | 0.39 | 0.30 | 0.30 | 0.00 |
| q-outbox-idempotent | 0.91 | 0.98 | 0.88 | 0.94 | 0.93 | 0.97 |
| q-grpc-bristol-hybrid | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-vision-birmingham | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| q-kotlin-low-latency | 0.97 | 0.98 | 0.30 | 0.53 | 0.53 | 1.00 |
| q-forecasting-sklearn | 0.98 | 0.97 | 0.98 | 0.98 | 0.98 | 0.97 |
| q-cardiff-last-week | — | — | — | — | — | — |
| q-rust-remote | — | — | — | — | — | — |
