"""588170 与同类半导体 ETF 的横向体检（不复权跳空检测 + 份额/规模变化）。"""

from __future__ import annotations

import polars as pl

DAILY = "data/etf_lifecycle/daily.parquet"
SHARES = "data/etf_shares/etf_shares.parquet"
PEERS = ["588170.SH", "512480.SH", "588200.SH", "588000.SH", "512760.SH", "159995.SZ"]


def main() -> None:
    d = pl.read_parquet(DAILY).with_columns(pl.col("date").cast(pl.Utf8))
    sh = pl.read_parquet(SHARES).with_columns(pl.col("date").cast(pl.Utf8))

    print(f"{'symbol':<11}{'rows':>5}{'start':>12}{'last':>8}{'split?':>8}"
          f"{'peak26':>9}{'dd':>8}{'low':>8}{'score':>8}{'share_x':>9}{'scale亿':>9}")
    for p in PEERS:
        sub = d.filter(pl.col("symbol") == p).sort("date").to_pandas()
        if sub.empty:
            print(p, "no data")
            continue
        sub["pc"] = sub["close"].shift(1)
        sub["gap"] = sub["open"] / sub["pc"] - 1
        jumps = sub[sub["gap"].abs() > 0.15]
        s = sh.filter(pl.col("symbol") == p).sort("date")
        n = s.height
        share_x = None
        scale = None
        if n:
            first = s["shares"][0]
            last_sh = s["shares"][-1]
            # 拆分会让首尾不可直接比，给原始倍数并标出拆分
            share_x = last_sh / first if first else None
            scale = last_sh * sub["close"].iloc[-1] / 1e8
        w26 = sub[sub["date"] >= "2026-01-01"]
        peak = w26["close"].max()
        last = sub["close"].iloc[-1]
        dd = last / peak - 1 if peak else float("nan")
        low = sub["close"].min()
        # 自 2026-11-01 起的低点
        w_nov = sub[sub["date"] >= "2026-11-01"]
        low_nov = w_nov["close"].min() if not w_nov.empty else float("nan")
        score = last / low_nov - 1 if low_nov == low_nov else float("nan")
        print(f"{p:<11}{len(sub):>5}{sub['date'].iloc[0]:>12}{last:>8.3f}"
              f"{str(len(jumps)):>8}{peak:>9.3f}{dd:>7.1%}{low:>8.3f}{score:>7.1%}"
              f"{(share_x if share_x else float('nan')):>9.1f}{(scale if scale else float('nan')):>9.0f}")
        for _, r in jumps.iterrows():
            print(f"    jump {r['date']} {r['gap']:+.1%} ratio={r['pc'] / r['open']:.3f}")

    print("\n份额序列（亿份，月初/月末采样）")
    for p in PEERS:
        s = sh.filter(pl.col("symbol") == p).sort("date")
        if not s.height:
            continue
        m = (s.with_columns((pl.col("shares") / 1e8).alias("yi"))
             .group_by(pl.col("date").str.slice(0, 7).alias("ym"))
             .agg(pl.col("yi").last()).sort("ym"))
        vals = {r["ym"]: r["yi"] for r in m.iter_rows(named=True)}
        picks = ["2025-12", "2026-03", "2026-06", "2026-07", "2026-09", "2026-11", "2026-12"]
        line = "  ".join(f"{k}:{vals.get(k, float('nan')):7.1f}" for k in picks)
        print(f"{p:<11}{line}")


if __name__ == "__main__":
    main()
