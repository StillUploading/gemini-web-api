#!/usr/bin/env bash
# Launch the OpenAI-compatible API on 127.0.0.1:8765.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
exec python3 -m gemini_web.server "$@"
