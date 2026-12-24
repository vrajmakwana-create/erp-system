"""Compatibility shim. The transformation functions now live in sim/common/transforms.py,
which the running Transformation Engine (sim/transformer) imports, so tests and pipeline
share one implementation. See that module for the mapping references (MAP-GL-*, D4 codes).
"""
from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from sim.common.transforms import *  # noqa: E402,F401,F403
from sim.common.transforms import _MINOR_UNITS  # noqa: E402,F401
