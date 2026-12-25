#!/bin/bash
# Run the API tests on a temporary synthetic fixture.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
exec uv run --quiet --no-project --python 3.12 --with pillow==12.0.0 python -W error::ResourceWarning "$here/tests/test_server.py" "$@"
