#!/bin/bash
# One-click launcher for drivingfalcon. No dependencies: the game is stdlib-only.
# Usage: ./start.sh [game options], e.g. ./start.sh --zen
set -u
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "drivingfalcon needs Python 3.8 or newer, but python3 was not found."
  echo "Install it from https://www.python.org/downloads/ (or run: xcode-select --install)."
  exit 1
fi

if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)'; then
  echo "drivingfalcon needs Python 3.8 or newer; found $(python3 --version 2>&1)."
  echo "Install a newer Python from https://www.python.org/downloads/."
  exit 1
fi

# exec hands the terminal to the game, so Ctrl+C goes straight to it and it
# restores the terminal on the way out.
exec python3 drivingfalcon.py "$@"
