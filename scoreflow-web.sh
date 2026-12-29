#!/usr/bin/env sh
# Set up Scoreflow (environment, engines, model weights) if needed and start the
# web interface. Extra arguments go to "python -m scoreflow web".
set -eu

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$here"

new_enough() {
    "$1" -c "import sys; raise SystemExit(sys.version_info < (3, 12))" >/dev/null 2>&1
}

python=""
for candidate in ".venv/bin/python" ".venv/Scripts/python.exe"; do
    if [ -x "$candidate" ]; then
        python="$candidate"
        break
    fi
done

if [ -n "$python" ]; then
    if ! new_enough "$python"; then
        echo "The environment in .venv uses Python older than 3.12." >&2
        echo "Delete the .venv folder and run this again." >&2
        exit 1
    fi
else
    base=""
    for candidate in python3.12 python3.13 python3.14 python3 python; do
        if command -v "$candidate" >/dev/null 2>&1 && new_enough "$candidate"; then
            base=$(command -v "$candidate")
            break
        fi
    done
    if [ -z "$base" ]; then
        echo "Python 3.12 or later is needed. Install it from https://www.python.org/downloads/ and run this again." >&2
        exit 1
    fi

    echo "Creating the environment in .venv ..."
    if command -v uv >/dev/null 2>&1 && uv venv .venv --python "$base"; then
        :
    else
        "$base" -m venv .venv
    fi
    for candidate in ".venv/bin/python" ".venv/Scripts/python.exe"; do
        if [ -x "$candidate" ]; then
            python="$candidate"
            break
        fi
    done
    if [ -z "$python" ]; then
        echo "The environment could not be created in .venv." >&2
        exit 1
    fi
fi

echo "Checking the packages and models ..."
if ! "$python" -m scoreflow.setup; then
    echo "Setup failed. Check your internet connection and run this again." >&2
    exit 1
fi

exec "$python" -m scoreflow web "$@"
