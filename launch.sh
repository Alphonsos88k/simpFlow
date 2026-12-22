#!/bin/sh
set -eu
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1 || ! python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >/dev/null 2>&1; then
    echo "Python 3.10 or newer is required. https://www.python.org/downloads/" >&2
    exit 1
fi
if [ "$#" -eq 0 ]; then
    python3 studio.py setup --check --auto-mcp || true
    exec python3 studio.py
fi
exec python3 studio.py "$@"

