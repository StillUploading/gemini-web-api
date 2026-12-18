"""Minimal logging used by the server and the backend."""

from __future__ import annotations

import sys


def log(message: str) -> None:
    """Write one line to stderr, unbuffered so it shows up immediately."""
    print(f"[server] {message}", file=sys.stderr, flush=True)
