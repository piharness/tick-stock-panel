"""第五批数据回填：修正 regime_history 的历史口径（一次性，可回滚）。

1) 评分口径修正（§3.2 #33）：seal_rate==0 / above_ma20_pct==0 的日期此前被 `or 0.5`
   当缺失中性化；用修正后的 `_compute_subscores` 重算这些日期。
2) index_pct 过期（审计主笔新增）：指数日K晚到导致 2026-12-15 index_pct=0，
   用当前指数日K重算不一致的日期（12-15 → -0.0014）。

备份先落到 data/_backup/regime_history-b5-20261215/；重算后 upsert + 重标 phase。
"""
from __future__ import annotations

import shutil
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import polars as pl

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import regime_builder as rb  # noqa: E402

DATA = ROOT / "data"
BACKUP = DATA / "_backup" / "regime_history-b5-20261215"


class Repo:
    def __init__(self, data_dir: Path):
        self.store = SimpleNamespace(data_dir=data_dir)
        self._index = None

    def get_instruments(self):
        p = self.store.data_dir / "instruments" / "instruments.parquet"
        return pl.read_parquet(p) if p.exists() else pl.DataFrame()

    def get_historical_shares(self):
        return pl.DataFrame()

    def get_enriched_range(self, start, end):  # 走 fallback 读取（与线上慢路径同源）
        return None

    def _partition_files_in_range(self, kind: str, start, end):
        base = self.store.data_dir / kind
        out = []
        for p in sorted(base.glob("date=*/part.parquet")):
            try:
                d = date.fromisoformat(p.parent.name[5:])
            except ValueError:
                continue
            if start <= d <= end:
                out.append(str(p))
        return out

    def get_index_daily(self, symbol, start, end, columns=None):
        if self._index is None:
            frames = []
            for p in sorted((self.store.data_dir / "kline_index_daily").glob("date=*/part.parquet")):
                try:
                    t = pl.read_parquet(p, columns=["symbol", "date", "close"])
                except Exception:
                    continue
                t = t.filter(pl.col("symbol") == symbol)
                if not t.is_empty():
                    frames.append(t)
            if not frames:
                self._index = pl.DataFrame()
            else:
                df = pl.concat(frames, how="diagonal_relaxed").sort("date")
                df = df.with_columns(
                    (pl.col("close") / pl.col("close").shift(1) - 1).alias("change_pct")
                )
                self._index = df
        df = self._index
        if df.is_empty():
            return pl.DataFrame()
        return df.filter((pl.col("date") >= start) & (pl.col("date") <= end))


def main():
    BACKUP.mkdir(parents=True, exist_ok=True)
    for name in ("part.parquet", "_enriched_fingerprints.json"):
        src = DATA / "regime_history" / name
        if src.exists():
            dst = BACKUP / name
            if not dst.exists():
                shutil.copy2(src, dst)
    print("backup:", sorted(p.name for p in BACKUP.iterdir()))

    repo = Repo(DATA)
    rb._REGIME_HISTORY_CACHE = None
    rb._REGIME_HISTORY_SIG = None
    hist = rb.load_regime_history(DATA)
    print("regime rows before:", hist.height, "latest:", hist["date"].max())

    zero_dates = set(
        hist.filter(
            (pl.col("seal_rate") == 0) | (pl.col("above_ma20_pct") == 0)
        )["date"].to_list()
    )
    index_stale = set(rb.detect_index_stale_dates(repo, DATA))
    affected = sorted(zero_dates | index_stale)
    print(f"zero-score dates={len(zero_dates)} index_stale={len(index_stale)} -> affected={len(affected)}")
    print("index stale:", [str(d) for d in sorted(index_stale)])
    if not affected:
        print("nothing to do")
        return
    segs = rb._split_contiguous(affected)
    print("segments:", [(str(a), str(b)) for a, b in segs])

    frames = []
    for a, b in segs:
        seg_df = rb.run_regime_batch(repo, start=a, end=b)
        if seg_df.is_empty():
            print("  empty segment", a, b)
            continue
        seg_df = seg_df.filter(pl.col("date").is_in(affected))
        if seg_df.is_empty():
            continue
        rb.upsert_regime_history(DATA, seg_df)
        frames.append(seg_df)
    if frames:
        new_rows = pl.concat(frames, how="diagonal_relaxed").sort("date")
        rb.refresh_phase_labels(DATA)
        rb._REGIME_HISTORY_CACHE = None
        rb._REGIME_HISTORY_SIG = None
        after = rb.load_regime_history(DATA)
        # 对比受影响日期的评分/状态
        before = hist.filter(pl.col("date").is_in(affected)).select(
            ["date", "score", "state", "seal_rate", "above_ma20_pct", "index_pct", "max_consecutive"]
        )
        aft = after.filter(pl.col("date").is_in(affected)).select(
            ["date", "score", "state", "seal_rate", "above_ma20_pct", "index_pct", "max_consecutive"]
        )
        j = before.join(aft, on="date", how="full", suffix="_new").sort("date")
        changed = j.filter(
            (pl.col("score") != pl.col("score_new"))
            | (pl.col("state") != pl.col("state_new"))
            | ((pl.col("index_pct") - pl.col("index_pct_new")).abs() > 1e-9)
        )
        print(f"updated rows={new_rows.height} changed(score/state/index)={changed.height}")
        print(changed.tail(15))
        print("latest after:", after.sort("date").tail(1).select(
            ["date", "score", "state", "index_pct", "seal_rate", "above_ma20_pct", "max_consecutive"]))
        # 检查指纹基线：本次未推进 floor；重算日期后续由 compute_regime_incremental 正常结算
    print("done")


if __name__ == "__main__":
    main()
