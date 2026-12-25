#!/bin/bash
# Start the local review page. Optional: GF_DATA (data folder), GF_REVIEW_PORT (default 8420).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
exec uv run --quiet --no-project --python 3.12 --with pillow==12.0.0 python "$here/server.py"
