"""Paths and defaults shared by every module."""

from __future__ import annotations

from pathlib import Path

# The project root is the parent of this package directory.
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Cookie jar written by cookies.py and read by everyone else.
DEFAULT_COOKIES = PROJECT_ROOT / "cookies.txt"

# Runtime state that is not meant to be read by a human.
CACHE_DIR = PROJECT_ROOT / ".cache"
ROTATE_MARKER = CACHE_DIR / "last_rotate"

# Minimum delay between two __Secure-1PSIDTS rotations, in seconds.
ROTATE_MIN_INTERVAL = 300
