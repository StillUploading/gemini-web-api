#!/usr/bin/env bash
# Launch the interactive Gemini chat from anywhere.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
exec python3 -m gemini_web.client "$@"
