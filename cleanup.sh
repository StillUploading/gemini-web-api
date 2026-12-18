#!/usr/bin/env bash
# Remove the imported cookies and the local traces.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
exec python3 -m gemini_web.cleanup "$@"
