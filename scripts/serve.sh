#!/bin/bash
set -euo pipefail

uvicorn backend.api.app:app \
  --host 0.0.0.0 \
  --port 8000 \
  --workers 1 \
  --loop uvloop \
  --http httptools
