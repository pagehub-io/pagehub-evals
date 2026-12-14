"""Pytest bootstrap so driver tests run cleanly from repo root or driver dir."""

from __future__ import annotations

import sys
from pathlib import Path

_DRIVER_ROOT = str(Path(__file__).resolve().parents[1])
if _DRIVER_ROOT not in sys.path:
    sys.path.insert(0, _DRIVER_ROOT)
