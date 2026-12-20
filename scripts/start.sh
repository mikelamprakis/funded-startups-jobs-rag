#!/bin/sh
# Container entry point: migrate, seed the demo idempotently, then serve.
set -e
alembic upgrade head
python -m app.cli seed
exec uvicorn app.api:app --host 0.0.0.0 --port 8000
