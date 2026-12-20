# Benchmarks

- `baseline.json`: the quality floor per mode (Recall@10, nDCG@10, MRR) and the frozen setup it
  was measured on. `tests/quality_gate/test_quality_gate.py` fails if a run falls more than the tolerance
  below it. Change it only on purpose: `python -m app.cli benchmark --repeats 0 --update-baseline`.
- `results/`: every full benchmark run (`test-<time>.json`, with every ranking) and the latest
  tables (`test-latest.md`). Produced by `python -m app.cli benchmark`.
