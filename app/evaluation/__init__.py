"""Measuring the search against hand-labelled queries (data/demo/queries.json).

    metrics.py     Recall@k, precision@k, nDCG@k, MRR, evidence found, leaks. Load the labels.
    benchmark.py   Run every labelled query through the keyword baseline and the five modes; report
                   quality and latency (`python -m app.cli benchmark`), and write the quality floor
                   that the eval gate test enforces (benchmarks/baseline.json).
    replay.py      One request through every mode, with a generated explanation of each move
                   (the /replay page).

The pass/fail checks live in tests/quality_gate/.
"""
