#!/usr/bin/env bash
# UrjaSense one-command start for macOS / Linux
set -e
cd "$(dirname "$0")"
PY=python3
command -v $PY >/dev/null 2>&1 || PY=python
if [ ! -x ".venv/bin/python" ]; then
  echo "Creating virtual environment..."
  $PY -m venv .venv
fi
source .venv/bin/activate
echo "Installing / checking packages (first run takes a few minutes)..."
python -m pip install --upgrade pip >/dev/null
python -m pip install -r requirements.txt
python run.py "$@"
