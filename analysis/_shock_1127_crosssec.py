"""2026-11-27 冲击日的横截面解剖：这一天到底有多少是「超跌反弹」？

计算已收归生产口径 `backend/app/services/narrative_audit.py::crosssec`——
页面上的「事件解剖」与本脚本必须是同一份实现，否则同一个 R² 会有两个值。
本脚本只负责调用它，并把结果写成研究产物，供 `docs/shock-2026-11-27-narratives.md` 引用。

口径（改之前先看模块 docstring）：
- 前 20 日收益的窗口不含冲击日，避免「涨了所以前期收益高」的同义反复；
- 规模用前一日成交额对数代理（instruments 无流通市值列）；
- 涨停按 10/20/30cm 推断，ST（5cm）会漏。

用法：
    backend/.venv/Scripts/python.exe analysis/_shock_1127_crosssec.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(r"D:/DSH/tick-stock-panel")
sys.path.insert(0, str(ROOT / "backend"))

from app.services import narrative_audit  # noqa: E402

SHOCK = "2026-11-27"
OUT = ROOT / "analysis" / "_shock_1127_crosssec.json"


def main() -> None:
    cs = narrative_audit.crosssec(ROOT / "data", SHOCK)
    if cs is None:
        raise SystemExit("日线不足，无法计算")
    OUT.write_text(json.dumps(cs, ensure_ascii=False, indent=1), encoding="utf-8")
    r = cs["regression"]
    print(
        f"{SHOCK} n={cs['n']} R²={r['r2']} coef={r['coef_std']} t={r['t']} "
        f"ρ={cs['spearman']}"
    )
    for b in cs["resid_by_board"]:
        print(f"  {b['board']:<4} n={b['n']:<5} 残差 {b['resid_med_pp']:+.2f}pp")


if __name__ == "__main__":
    main()
