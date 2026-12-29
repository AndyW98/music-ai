#!/usr/bin/env sh
# Start the Scoreflow web interface. Extra arguments go to "python -m scoreflow web".
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$here"

python=""
for candidate in ".venv/bin/python" ".venv/Scripts/python.exe"; do
    if [ -x "$candidate" ]; then
        python="$candidate"
        break
    fi
done
if [ -z "$python" ]; then
    for candidate in python3 python; do
        if command -v "$candidate" >/dev/null 2>&1; then
            python="$candidate"
            break
        fi
    done
fi
if [ -z "$python" ]; then
    echo "Python 3.12 or later was not found. See docs/getting-started.md." >&2
    exit 1
fi

if ! "$python" -c "import sys; raise SystemExit(sys.version_info < (3, 12))" >/dev/null 2>&1; then
    echo "Python 3.12 or later is required, but $python is older or not working." >&2
    exit 1
fi

if ! "$python" -c "import scoreflow.web.server" >/dev/null 2>&1; then
    echo "Scoreflow's dependencies are not installed for $python." >&2
    echo "Create the environment first:" >&2
    echo "  python3 -m venv .venv" >&2
    echo "  .venv/bin/python -m pip install -r requirements.txt" >&2
    exit 1
fi

exec "$python" -m scoreflow web "$@"
