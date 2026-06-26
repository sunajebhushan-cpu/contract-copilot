#!/usr/bin/env python3
"""Backwards-compatible shim for the deterministic engine.

The engine now lives in :mod:`contract_copilot.engine`. This top-level module preserves
the historical import path (``import engine`` / ``from engine import review``) and the
``python3 engine.py [file.txt ...]`` CLI documented in CLAUDE.md.
"""
from __future__ import annotations

import sys

from contract_copilot.engine import (  # noqa: F401 - re-exported for backwards compatibility
    ADDED_CLAUSE_MARKERS,
    CANON_TERMS,
    ENTITY,
    EXTRA_CONTENT_MAX_INSERT,
    ROOT,
    SIGNATORY,
    TEMPLATE_FILES,
    TERM_ANCHORS,
    TERM_PASS,
    TERM_WEAKEN_PHRASES,
    detect_template_type,
    extract_term,
    normalize,
    review,
    termination_weakened,
)
from contract_copilot.engine import _main as _engine_main

if __name__ == "__main__":
    raise SystemExit(_engine_main(sys.argv[1:]))
