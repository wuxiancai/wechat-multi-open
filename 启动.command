#!/bin/bash
set -e
cd "$(dirname "$0")"

PYTHON=""
for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3 2>/dev/null || true)"; do
  if [ -n "$candidate" ] && [ -x "$candidate" ] && "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then
    PYTHON="$candidate"
    break
  fi
done

if [ -z "$PYTHON" ]; then
  osascript -e 'display dialog "需要 Python 3.10 或更高版本。请先安装 Python 3.12，然后重新打开本程序。" buttons {"好"} default button 1'
  exit 1
fi
exec "$PYTHON" app.py
