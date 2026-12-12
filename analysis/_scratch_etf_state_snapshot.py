"""全部股票型 ETF 的生命周期状态快照（2026-12-11），按「距本轮低点」升序。

状态：对每只 ETF 用自身不复权收盘价跑 market_lifecycle.Lifecycle（θ 默认，confirmed_index 重放）。
排序：dist_from_low = 最新收盘 / run_low - 1，越小越接近本轮底部。
附带 toward_pct = 还需上涨多少才触及「底部确认」阈值（仅下行/底部形成有意义）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, "backend")

import polars as pl  # noqa: E402

from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle, STATE_LABELS  # noqa: E402

SRC = Path("data/.scratch/etf_tp/all_daily.parquet")
META = Path("data/instruments_etf/instruments_etf.parquet")
OUT = Path("data/.scratch/etf_tp/etf_state_snapshot.parquet")


def main() -> None:
    raw = pl.read_parquet(SRC)
    meta = pl.read_parquet(META).select(["symbol", "name"])
    # 名称里没有「货币」但实为货币/现金理财的场内基金：价格恒在 100 元，必须剔除
    money_kw = "快线|添益|日利|日日鑫|天天金|财富宝|快钱|现金|理财|保证金|货币"
    meta = meta.filter(~pl.col("name").str.contains(money_kw))
    raw = raw.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    raw = raw.filter((pl.col("close") > 0) & (pl.col("volume") > 0)).sort(["symbol", "date"])

    rows, short = [], []
    for sym, sub in raw.group_by("symbol", maintain_order=True):
        sym = sym[0] if isinstance(sym, tuple) else sym
        sub = sub.sort("date")
        if sub.height < 500:
            short.append((sym, sub.height))
            continue
        try:
            lc = Lifecycle(sym, sub.select(["date", "close", "volume"]), DEFAULT_THRESHOLD, with_stats=False)
            st = lc.state
            now = float(lc.close[-1])
            low, high = st.run_low, st.run_high
            if not low or not high:
                continue
            rows.append({
                "symbol": sym,
                "state": st.state,
                "state_label": STATE_LABELS.get(st.state, st.state),
                "since": st.since,
                "age_days": st.age_days,
                "last": round(now, 3),
                "last_date": lc.dates[-1],
                "dist_from_low": round(now / low - 1, 4),
                "drawdown": round(now / high - 1, 4),
                "toward_pct": round(st.toward_px / now - 1, 4) if st.toward_px else None,
                "stale": bool(st.stale),
                "bars": sub.height,
                "first": lc.dates[0],
            })
        except Exception as exc:  # noqa: BLE001
            short.append((sym, f"ERR {type(exc).__name__}"))

    res = pl.DataFrame(rows).join(meta, on="symbol", how="left")
    res = res.filter(pl.col("name").is_not_null()).sort("dist_from_low")
    res.write_parquet(OUT)
    res.select(["symbol", "name", "state_label", "last", "dist_from_low", "drawdown",
                "toward_pct", "age_days", "since", "stale", "first"])
    res.write_csv("data/.scratch/etf_tp/etf_state_20261211.csv")
    print(f"可算状态 {res.height} 只；历史不足 {len(short)} 只（<500 根或异常）")
    print("\n状态分布：")
    print(res["state_label"].value_counts().sort("count", descending=True))
    cols = ["symbol", "name", "state_label", "last", "dist_from_low", "drawdown",
            "toward_pct", "age_days", "since", "stale"]
    bf = res.filter(pl.col("state") == "bottom_forming").sort("dist_from_low")
    dt = res.filter(pl.col("state") == "downtrend").sort("dist_from_low")
    print(f"\n=== 底部形成 {bf.height} 只，按距本轮低点升序（前 35） ===")
    print(bf.head(35).select(cols).to_pandas().to_string(index=False))
    print(f"\n=== 下行 {dt.height} 只，按距本轮低点升序（前 15） ===")
    print(dt.head(15).select(cols).to_pandas().to_string(index=False))
    print("\n512400 位置：")
    one = res.filter(pl.col("symbol") == "512400.SH")
    print(one.select(cols).to_pandas().to_string(index=False))
    rank_all = res.with_row_index("i").filter(pl.col("symbol") == "512400.SH")["i"][0] + 1
    rank_bf = bf.with_row_index("i").filter(pl.col("symbol") == "512400.SH")["i"][0] + 1
    print(f"  全表 {res.height} 只中按距低点排第 {rank_all}；底部形成 {bf.height} 只中排第 {rank_bf}")
    print(f"  dist_from_low 中位 {res['dist_from_low'].median():.2%}，"
          f"底部形成组中位 {bf['dist_from_low'].median():.2%}")


if __name__ == "__main__":
    main()
