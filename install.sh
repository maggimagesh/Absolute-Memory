#!/bin/sh
# Absolute-Memory installer. Usage: ./install.sh [--agents claude-code,codex,gemini,antigravity,cursor]
set -e
command -v python3 >/dev/null 2>&1 || { echo "python3 (3.8+) is required" >&2; exit 1; }
python3 -c 'import sqlite3; sqlite3.connect(":memory:").execute("create virtual table t using fts5(a)")' 2>/dev/null \
  || { echo "your python3 sqlite3 lacks FTS5" >&2; exit 1; }
DIR=$(cd "$(dirname "$0")" && pwd)
exec python3 "$DIR/plugin/amem.py" install "$@"
