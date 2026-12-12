"""盘后预计算 `/lifecycle` 面板（5 指数 × 5 阈值），把页面冷启从秒级降到几十毫秒。

盘中不需要它：面板只在 index_history 变动后才换一份，`market_lifecycle.build()`
会用 stat 指纹判新旧，旧了就回落到现场算。所以这个脚本既可以在收盘后手动跑，
也可以由 reconciler 的 `lifecycle_board` 项自动跑（`due` = 行情已齐 + 16:10 后）。

用法：
    backend/.venv/Scripts/python.exe analysis/_precompute_lifecycle_board.py
    docker exec TickFlow_Stock_Panel sh -c "cd /app && uv run python analysis/_precompute_lifecycle_board.py"
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import lifecycle_board  # noqa: E402


def main() -> int:
    data_dir = ROOT / "data"
    out = lifecycle_board.build(data_dir)
    path = lifecycle_board.board_path(data_dir)
    if not out["entries"]:
        print("没有任何组合可算：index_history 里缺少长历史日线")
        return 1
    size_kb = path.stat().st_size / 1024 if path.exists() else 0
    print(json.dumps({
        **out,
        "path": str(path),
        "size_kb": round(size_kb),
        "symbols": list(lifecycle_board.BOARD_SYMBOLS),
        "thresholds": list(lifecycle_board.BOARD_THRESHOLDS),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
