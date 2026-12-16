"""兼容转出：形态定义唯一实现在 `backend/app/services/k3_patterns.py`。

研究脚本（`_k3_lifecycle_batch.py` / `_k3_audit.py`）与页面快照共用同一套定义，
不在 analysis 里维护第二份。
"""
from __future__ import annotations

import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from app.services.k3_patterns import (
    CAT_NAMES,
    CLASSIC_DEFS,
    DIR_NAMES,
    VOLUME_CLASSES,
    VOLUME_CN,
    build_features,
    iter_patterns,
    pattern_definition,
    volume_class,
)

__all__ = ["CAT_NAMES", "CLASSIC_DEFS", "DIR_NAMES", "VOLUME_CLASSES", "VOLUME_CN",
           "build_features", "iter_patterns", "pattern_definition", "volume_class"]
