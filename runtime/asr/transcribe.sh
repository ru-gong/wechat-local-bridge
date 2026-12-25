#!/bin/bash
# Usage: transcribe.sh <audio-file> [out.txt]  -> prints text to stdout, also writes .txt
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$DIR/venv/bin/python" "$DIR/transcribe.py" "$@"
