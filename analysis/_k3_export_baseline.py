"""导出页面用的全样本历史基线（一次性/手动维护口子）。

读 `data/.scratch/k3/results_long_baseline.parquet`（**去重叠**：截至最近 3 月窗口前一日），
压成 `backend/app/services/k3_baseline.json`：
  patterns[code].boards[board].horizons[horizon] = {
      n, days, mean, median, t, pos_cycles, n_cycles, states{state:[mean,days,n,t]}
  }
它是慢变量，不需要每天重算；近 3 个月趋势由后端 `k3_snapshot.py` 按数据日按需算。
基线 as_of 必须早于快照 window.start（快照会拒绝重叠基线）。

用法（先生成去重叠回测产物）：
  K3_EXCLUDE_WINDOW_DAYS=63 K3_OUT=results_long_baseline.parquet \\
    K3_META_OUT=run_meta_baseline.json \\
    backend/.venv/Scripts/python.exe analysis/_k3_lifecycle_batch.py
  backend/.venv/Scripts/python.exe analysis/_k3_export_baseline.py
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / "data" / ".scratch" / "k3"
SRC = SCRATCH / "results_long_baseline.parquet"
META = SCRATCH / "run_meta_baseline.json"
OUT = ROOT / "backend" / "app" / "services" / "k3_baseline.json"
HORIZONS = (3, 5, 10, 20)


def _r(v, d=6):
    if v is None:
        return None
    f = float(v)
    return None if not np.isfinite(f) else round(f, d)


def main() -> None:
    ap = argparse.ArgumentParser(description="导出去重叠的历史基线 k3_baseline.json")
    ap.add_argument("--src", default=str(SRC))
    ap.add_argument("--meta", default=str(META))
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    src, meta_path, out_path = Path(args.src), Path(args.meta), Path(args.out)
    if not src.exists():
        raise SystemExit(f"缺少去重叠回测产物 {src}；先按文档运行 K3_EXCLUDE_WINDOW_DAYS=63 的 _k3_lifecycle_batch.py")
    df = pl.read_parquet(src)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    patterns: dict[str, dict] = {}
    codes = (df.filter(pl.col("level") == "board")
             .select(["code", "family", "cn"]).unique().sort("code").to_dicts())
    for meta_p in codes:
        patterns[meta_p["code"]] = {"family": meta_p["family"], "cn": meta_p["cn"], "boards": {}}

    # 完整轮次：由 meta 的 cycles 派生（partial 残段不计）；轮次编号随统一数据域变化（1996 起）
    complete_cycles = [int(s["no"]) for s in (meta.get("cycles") or []) if not s.get("partial")]
    cyc = df.filter((pl.col("level") == "cycle")
                    & pl.col("cycle").is_in(complete_cycles)).to_pandas()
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

    # 筹码参与度档：board × band，以及 board × cycle × band 的轮次正计数（#14–#20）
    chip_map: dict[tuple[str, int, int], dict] = {}
    chip_rows = df.filter(pl.col("level") == "chip").to_pandas()
    for r in chip_rows.itertuples():
        chip_map.setdefault((r.code, int(r.board), int(r.horizon)), {})[r.chip] = [
            _r(r.mean_exc), int(r.n_days), int(r.n), _r(r.t_day, 2)]
    chip_cyc = df.filter((pl.col("level") == "chip_cycle")
                         & pl.col("cycle").is_in(complete_cycles)).to_pandas()
    chip_cyc_agg = (chip_cyc.assign(pos=chip_cyc["mean_exc"] > 0)
                    .groupby(["code", "board", "horizon", "chip"])
                    .agg(pos=("pos", "sum"), n=("pos", "size")).reset_index())
    chip_cyc_map = {(r.code, int(r.board), int(r.horizon), r.chip): (int(r.pos), int(r.n))
                    for r in chip_cyc_agg.itertuples()}
    for key, bands in chip_map.items():
        for band, arr in bands.items():
            pos_c, n_c = chip_cyc_map.get((*key, band), (0, 0))
            arr.extend([pos_c, n_c])
    # 状态 × 筹码档：board × state × band
    state_chip_map: dict[tuple[str, int, int], dict] = {}
    sc_rows = df.filter(pl.col("level") == "state_chip").to_pandas()
    for r in sc_rows.itertuples():
        state_chip_map.setdefault((r.code, int(r.board), int(r.horizon)), {}) \
            .setdefault(r.state, {})[r.chip] = [_r(r.mean_exc), int(r.n_days), int(r.n), _r(r.t_day, 2)]

    # 3 根成交额比例（vol 层用 state 列存量能形态 up/down/peak/trough/flat）
    vol_map: dict[tuple[str, int, int], dict] = {}
    for r in df.filter(pl.col("level") == "vol").to_pandas().itertuples():
        vol_map.setdefault((r.code, int(r.board), int(r.horizon)), {})[r.state] = [
            _r(r.mean_exc), int(r.n_days), int(r.n), _r(r.t_day, 2)]
    vol_cyc = df.filter((pl.col("level") == "vol_cycle")
                        & pl.col("cycle").is_in(complete_cycles)).to_pandas()
    vol_cyc_agg = (vol_cyc.assign(pos=vol_cyc["mean_exc"] > 0)
                   .groupby(["code", "board", "horizon", "state"])
                   .agg(pos=("pos", "sum"), n=("pos", "size")).reset_index())
    vol_cyc_map = {(r.code, int(r.board), int(r.horizon), r.state): (int(r.pos), int(r.n))
                   for r in vol_cyc_agg.itertuples()}
    for key, classes in vol_map.items():
        for vc, arr in classes.items():
            pos_c, n_c = vol_cyc_map.get((*key, vc), (0, 0))
            arr.extend([pos_c, n_c])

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
            "chips": chip_map.get((code, b, h), {}),
            "state_chips": state_chip_map.get((code, b, h), {}),
            "vols": vol_map.get((code, b, h), {}),
        }
        boards = patterns[code]["boards"]
        boards.setdefault(str(b), {"horizons": {}})["horizons"][str(h)] = rec

    out = {
        "version": 5,
        "as_of": meta.get("as_of"),
        "cutoff": meta.get("as_of"),
        "start": meta.get("start"),
        "cost_rt": 0.0015,
        "complete_cycles": complete_cycles,
        "partial_cycles": [int(s["no"]) for s in (meta.get("cycles") or []) if s.get("partial")],
        "chip_bands": meta.get("chip_bands") or [],
        "vol_classes": meta.get("vol_classes") or [],
        "note": ("去重叠历史基线：截至 as_of（近 3 月窗口前一日）；states 为 [mean 超额, n_days 事件日, n 事件数, t_day]；"
                 "chips 为 [mean 超额, n_days, n, t_day, 正轮次数, 轮次数]（成交额 3 年分位档，2005 起不足 3 年窗口的日子不参与）；"
                 "state_chips 为 state × chip 的 [mean, n_days, n, t_day]；"
                 "vols 为 3 根成交额比例关系（up/down/peak/trough/flat）的 [mean, n_days, n, t_day, 正轮次数, 轮次数]"),
        "patterns": patterns,
    }
    out_path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"patterns={len(patterns)} -> {out_path} ({out_path.stat().st_size/1024:.0f} KB), "
          f"as_of={out['as_of']} (cutoff)")


if __name__ == "__main__":
    main()
