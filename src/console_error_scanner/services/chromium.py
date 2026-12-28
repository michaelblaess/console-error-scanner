"""Gemeinsame Start-Entscheidung fuer Scanner und Vorschau."""

from __future__ import annotations

import os
import sys


def sandbox_enabled() -> bool:
    """True, ausser unter Linux als root - dort startet Chromium nur ohne Sandbox."""
    if sys.platform == "linux":
        return os.geteuid() != 0
    return True
