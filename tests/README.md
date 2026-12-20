# Tests

| Folder | What it checks | Needs |
| --- | --- | --- |
| `unit/` | Single pieces against hand-worked answers: BM25 scores, HTML-to-text, chunking, request parsing, expansion, RRF | nothing (fast) |
| `integration/` | The whole system: seeding, search in every mode, trust guarantees on the cards, the trace, the replay, and the live-refresh rules on a mocked network | the database and models |
| `quality_gate/` | **Retrieval quality.** `test_quality_gate.py` is the evaluation itself: it runs every labelled query in every mode and fails on any leak, missing quote or wrong filter, or if Recall@10 / nDCG@10 / MRR drops more than 0.02 below `benchmarks/baseline.json`. The other three files check what the gate relies on: the labels (`test_labels.py`), the metric maths (`test_metrics.py`) and the benchmark tool (`test_benchmark_harness.py`) | the database and models |

```bash
uv run pytest                 # everything (~1 min)
uv run pytest tests/unit      # fast, no database
uv run pytest tests/quality_gate     # the eval gate and its supporting checks
uv run pytest -m "not integration"   # whatever runs without the database
```

When a change *should* move the numbers (a better model, a new chunker), regenerate the floor
on purpose and commit the diff of `benchmarks/baseline.json` with a reason:

```bash
uv run python -m app.cli benchmark --repeats 0 --update-baseline
```
