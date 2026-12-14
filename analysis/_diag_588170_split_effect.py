"""拆分会把不复权 ETF 的五态机读错吗？——同批半导体 ETF 复权/不复权对照。

判定拆分：单日 open/prev_close - 1 < -30%，且 prev_close/open 取整落在 2..5（除权而非跌停）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle  # noqa: E402

DAILY = "data/etf_lifecycle/daily.parquet"
PEERS = ["588170.SH", "512480.SH", "588200.SH", "588000.SH", "512760.SH", "159995.SZ"]


def split_points(frame: pl.DataFrame) -> list[tuple[str, int]]:
    """返回 [(除权日, 整数比率)]，比率表示除权后价格 × 比率 = 除权前价格。"""
    pdf = frame.select(["date", "open", "close"]).to_pandas()
    pdf["pc"] = pdf["close"].shift(1)
    pdf["gap"] = pdf["open"] / pdf["pc"] - 1
    out = []
    for _, r in pdf[pdf["gap"] < -0.30].iterrows():
        ratio = round(r["pc"] / r["open"])
        if 2 <= ratio <= 5:
            out.append((str(r["date"]), ratio))
    return out


def adjust(frame: pl.DataFrame, splits: list[tuple[str, int]]) -> pl.DataFrame:
    out = frame
    for date, ratio in splits:
        px = [pl.when(pl.col("date") < date).then(pl.col(c) / ratio)
              .otherwise(pl.col(c)).alias(c) for c in ("open", "high", "low", "close")]
        vol = (pl.when(pl.col("date") < date).then(pl.col("volume") * ratio)
               .otherwise(pl.col("volume")).alias("volume"))
        out = out.with_columns(px + [vol])
    return out


def state_of(frame: pl.DataFrame) -> dict:
    lc = Lifecycle("X", frame.select(["date", "close", "volume"]),
                   DEFAULT_THRESHOLD, with_stats=False)
    st = lc.state
    now = float(lc.close[-1])
    return {
        "state": st.state,
        "label": st.label,
        "since": st.since,
        "run_low": st.run_low,
        "run_high": st.run_high,
        "dist_from_low": now / st.run_low - 1 if st.run_low else None,
        "drawdown": now / st.run_high - 1 if st.run_high else None,
        "n_pivots": len(lc.pivots),
        "n_cycles": len(lc.cycles),
        "worst_dn": min((c.dn.ret for c in lc.cycles if c.dn and c.dn.ret is not None), default=None),
        "top": lc.pivots[-2].date if len(lc.pivots) > 1 else None,
        "last_low": min([c.dn.end.date for c in lc.cycles
                         if c.dn is not None and c.dn.end is not None], default=None),
    }


def main() -> None:
    d = pl.read_parquet(DAILY).with_columns(pl.col("date").cast(pl.Utf8))
    for p in PEERS:
        raw = d.filter(pl.col("symbol") == p).sort("date")
        if raw.height == 0:
            continue
        sp = split_points(raw)
        adj = adjust(raw, sp) if sp else raw
        a, b = state_of(raw), state_of(adj)
        flag = "SAME" if a["state"] == b["state"] else "**DIFF**"
        print(f"\n{p}  rows={raw.height}  splits={sp}  {flag}")
        for k in ("state", "label", "since", "drawdown", "dist_from_low", "n_pivots", "worst_dn"):
            va, vb = a[k], b[k]
            if isinstance(va, float) and va is not None:
                print(f"   {k:<14} raw={va:+.2%}  adj={vb:+.2%}")
            else:
                print(f"   {k:<14} raw={va}  adj={vb}")


if __name__ == "__main__":
    main()
