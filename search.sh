#!/usr/bin/env sh
# jobbot quick search for macOS and Linux: ./search.sh
# The first run creates a Python environment in .venv and installs jobbot (a few minutes).
set -e
cd "$(dirname "$0")"

venv_python() {
  for p in .venv/bin/python .venv/Scripts/python.exe; do  # Scripts/: Git Bash on Windows
    if [ -x "$p" ]; then echo "$p"; return; fi
  done
}

if [ -z "$(venv_python)" ]; then
  PY=
  for c in python3 python3.14 python3.13 python3.12 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
      PY=$c
      break
    fi
  done
  if [ -z "$PY" ]; then
    echo "jobbot needs Python 3.12 or newer: https://www.python.org/downloads/"
    exit 1
  fi
  echo "First run: installing jobbot in .venv (a few minutes)..."
  # pip's messages go to a log, shown only if something fails
  if ! { "$PY" -m venv .venv && "$(venv_python)" -m pip install --upgrade pip && "$(venv_python)" -m pip install -e .; } \
      > install.log 2>&1; then
    cat install.log
    rm -rf .venv install.log
    echo "The installation failed (the messages above say why). Fix that and run ./search.sh again."
    exit 1
  fi
  mv install.log .venv/
fi

"$(venv_python)" -m jobbot search "$@"
echo "Results: my-search/results.html"
