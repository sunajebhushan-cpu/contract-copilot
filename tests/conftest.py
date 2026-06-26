"""Shared pytest fixtures/paths for the Contract Co-pilot test suite.

Ensures the repo root is importable so ``import contract_copilot`` works whether tests
are run via ``pytest`` from the repo root or as a bare script.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
