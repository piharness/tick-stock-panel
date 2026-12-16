"""ETF 主题/池/生命周期共享口径 —— 转发层（唯一实现在 backend）。

2026-12-15 起 `theme_of`/`canon_theme`/`category_of`/`load_meta`/`build_theme_panel`/
`lifecycle_calendar` 的唯一实现移到 `backend/app/services/etf_theme_core.py`
（`/etf-signals` 页面快照、历史基线、`etf_lifecycle.py` 三方共用）。
本文件保留 import 兼容：`analysis/_etf_k3_baseline.py` 等研究脚本继续按
`import _etf_theme_core as core` 使用。
"""
from __future__ import annotations

from app.services.etf_theme_core import (  # noqa: F401
    ALIAS,
    BROAD,
    BROAD_EXACT,
    COST_RT,
    ETF_EXCLUDE,
    ETF_EXCLUDE_SYMBOLS,
    EXTRA_MANAGERS,
    HORIZONS,
    MANAGERS,
    MIN_AMOUNT,
    WINDOW,
    build_theme_panel,
    canon_theme,
    category_of,
    complete_cycle_nos,
    cycle_of,
    forward_returns,
    lifecycle_calendar,
    load_meta,
    theme_of,
)
