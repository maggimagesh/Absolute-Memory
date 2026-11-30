#!/bin/sh
# Remove Absolute-Memory hooks/MCP from every agent. Keeps ~/.absolute-memory unless --purge.
DIR=$(cd "$(dirname "$0")" && pwd)
exec python3 "$DIR/plugin/amem.py" uninstall "$@"
