"""导出页面用的全样本历史基线（一次性/手动维护口子）。

读 `data/.scratch/k3/results_long.parquet`（全量回测产物），压成
`backend/app/services/k3_baseline.json`：
  patterns[code].boards[board].horizons[horizon] = {
      n, days, mean, median, t, pos_cycles, n_cycles, states{state:[mean,days,n]}
  }
它是慢变量（2005-01～2026-12 的 7 个完整生命周期轮次），不需要每天重算；
近期 3 个月趋势由后端 `k3_snapshot.py` 按数据日按需算。

用法（先跑过 _k3_lifecycle_batch.py）：
  backend/.venv/Scripts/python.exe analysis/_k3_export_baseline.py
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "data" / ".scratch" / "k3" / "results_long.parquet"
OUT = ROOT / "backend" / "app" / "services" / "k3_baseline.json"
BOARDS = ("0", "1", "2", "3")
HORIZONS = (3, 5, 10, 20)


def _r(v, d=6):
    if v is None:
        return None
    f = float(v)
    return None if not np.isfinite(f) else round(f, d)


def main() -> None:
    df = pl.read_parquet(SRC)
    meta = json.loads((ROOT / "data" / ".scratch" / "k3" / "run_meta.json")
                      .read_text(encoding="utf-8"))
    patterns: dict[str, dict] = {}
    codes = (df.filter(pl.col("level") == "board")
             .select(["code", "family", "cn"]).unique().sort("code").to_dicts())
    for meta_p in codes:
        patterns[meta_p["code"]] = {"family": meta_p["family"], "cn": meta_p["cn"], "boards": {}}

    # 完整的轮次计数（#14–#20；年轻板块只有其实际覆盖的轮次）
    cyc = df.filter((pl.col("level") == "cycle") & pl.col("cycle").is_between(14, 20)).to_pandas()
    cyc_agg = (cyc.assign(pos=cyc["mean_exc"] > 0)
               .groupby(["code", "board", "horizon"])
               .agg(pos_cycles=("pos", "sum"), n_cycles=("pos", "size"))).reset_index()
    cyc_map = {(r.code, int(r.board), int(r.horizon)): (int(r.pos_cycles), int(r.n_cycles))
               for r in cyc_agg.itertuples()}

    board_rows = df.filter(pl.col("level") == "board").to_pandas()
    state_rows = df.filter(pl.col("level") == "state").to_pandas()
    state_map: dict[tuple[str, int, int], dict] = {}
    for r in state_rows.itertuples():
        state_map.setdefault((r.code, int(r.board), int(r.horizon)), {})[r.state] = [
            _r(r.mean_exc), int(r.n_days), int(r.n), _r(r.t_day, 2)]

    for r in board_rows.itertuples():
        code, b, h = r.code, int(r.board), int(r.horizon)
        if b not in (0, 1, 2, 3) or h not in HORIZONS:
            continue
        pos, ncy = cyc_map.get((code, b, h), (0, 0))
        rec = {
            "n": int(r.n), "days": int(r.n_days), "stocks": int(r.n_stocks),
            "mean": _r(r.mean_exc), "median": _r(r.median_exc), "t": _r(r.t_day, 2),
            "pos_cycles": pos, "n_cycles": ncy,
            "states": state_map.get((code, b, h), {}),
        }
        boards = patterns[code]["boards"]
        boards.setdefault(str(b), {"horizons": {}})["horizons"][str(h)] = rec

    out = {
        "version": 2,
        "as_of": meta.get("as_of"),
        "start": meta.get("start"),
        "cost_rt": 0.0015,
        "complete_cycles": [14, 15, 16, 17, 18, 19, 20],
        "note": "全样本历史基线（2005-01-04~as_of）；states 为 [mean 超额, n_days 事件日, n 事件数, t_day]",
        "patterns": patterns,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"patterns={len(patterns)} -> {OUT} ({OUT.stat().st_size/1024:.0f} KB), as_of={out['as_of']}")


if __name__ == "__main__":
    main()
