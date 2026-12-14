"""588170（科创半导体ETF华夏）生命周期体检。

用途：查这只 ETF 在生命周期口径下有什么"猫腻"——
① 数据里有没有不复权跳空（份额拆分）被读成暴跌；
② 复权前后五态机、轮次结构差多少；
③ 不足 500 日是否本该被判"不可判"。
"""

from __future__ import annotations

import sys
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services.market_lifecycle import (  # noqa: E402
    DEFAULT_THRESHOLD,
    Lifecycle,
)

SYMBOL = "588170.SH"
DAILY = Path("data/etf_lifecycle/daily.parquet")
SPLIT_DATE = "2026-07-06"
SPLIT_RATIO = 3.0


def load() -> pl.DataFrame:
    raw = pl.read_parquet(DAILY).filter(pl.col("symbol") == SYMBOL).sort("date")
    raw = raw.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    return raw


def adjust(raw: pl.DataFrame) -> pl.DataFrame:
    px = [pl.when(pl.col("date") < SPLIT_DATE).then(pl.col(c) / SPLIT_RATIO)
          .otherwise(pl.col(c)).alias(c) for c in ("open", "high", "low", "close")]
    vol = (pl.when(pl.col("date") < SPLIT_DATE).then(pl.col("volume") * SPLIT_RATIO)
           .otherwise(pl.col("volume")).alias("volume"))
    return raw.with_columns(px + [vol])


def report(tag: str, frame: pl.DataFrame) -> None:
    lc = Lifecycle(SYMBOL, frame.select(["date", "close", "volume"]),
                   DEFAULT_THRESHOLD, with_stats=False)
    st = lc.state
    now = float(lc.close[-1])
    print("=" * 68)
    print(f"{tag}  rows={frame.height}  {frame['date'][0]} ~ {frame['date'][-1]}")
    print(f"  state={st.state} label={st.label} since={st.since} age={st.age_days} stale={st.stale}")
    print(f"  run_low={st.run_low} run_high={st.run_high} now={now:.3f}")
    print(f"  ref={st.ref_date}@{st.ref_px} toward={st.toward_px} back={st.back_px}")
    dl = now / st.run_low - 1 if st.run_low else float("nan")
    dd = now / st.run_high - 1 if st.run_high else float("nan")
    print(f"  dist_from_low={dl:+.2%} drawdown={dd:+.2%}")
    print("  pivots:")
    for p in lc.pivots:
        print(f"    {p.date} {p.kind:<4} {p.price:9.3f} conf_idx={p.confirmed_index}")
    print(f"  cycles n={len(lc.cycles)}")
    for c in lc.cycles:
        up = c.up
        dn = c.dn
        dn_end = (dn.end.date if dn and dn.end else ("NOW" if dn else "-"))
        dn_ret = f"{dn.ret:+.1%}" if dn and dn.ret is not None else "-"
        print(f"    #{c.no} up {up.start.date}->{up.end.date if up.end else 'NOW'} "
              f"{up.ret:+.1%} {up.months:.1f}月 | dn {dn.start.date if dn else '-'}->{dn_end} {dn_ret}")


def main() -> None:
    raw = load()
    print(f"raw rows={raw.height}  {raw['date'][0]} ~ {raw['date'][-1]}")
    pdf = raw.to_pandas()
    pdf["pc"] = pdf["close"].shift(1)
    pdf["gap"] = pdf["open"] / pdf["pc"] - 1
    jumps = pdf[pdf["gap"].abs() > 0.15]
    print(f"跳空 >15% 的交易日：{len(jumps)}")
    for _, r in jumps.iterrows():
        print(f"  {r['date']} open={r['open']:.3f} prev_close={r['pc']:.3f} gap={r['gap']:+.1%} "
              f"ratio={r['pc'] / r['open']:.4f}")
    report("RAW 不复权", raw)
    report("ADJ 1:3 前复权", adjust(raw))


if __name__ == "__main__":
    main()
