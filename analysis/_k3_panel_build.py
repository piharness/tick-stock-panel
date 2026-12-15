"""构建「3 根 K 线组合 × 生命周期」研究的特征面板（一次性缓存）。

口径（与 docs/strong-stock-lifecycle-20261214.md 同一套数据边界）
---------------------------------------------------------------
* 主面板：`data/kline_daily_enriched/date=*/part.parquet` 的 `change_pct`（小数制
  日收益，复权口径）与 `open/high/low/close`（前复权）。**跨分区 qfq 基准会漂移**，
  所以本脚本不保存任何跨日价格水平，只保存**当日比值**：
      oc = open/close, hc = high/close, lc = low/close
  这些量对当日复权因子不变；隔夜跳空由 `oc[t]*(1+ret[t])-1` 得到，跨日收益由
  `ret` 的累计对数收益得到——全部只用分区内比值与 `change_pct`，不比较跨分区 close。
* 退市/无分红记录股：`data/backfill_20261117/stock_gap_daily.parquet`（与主面板
  不重叠的 307 只）。它们只有原始 OHLC，没有复权因子；沿用强势股研究的启发式：
  单日跌幅 < -25% 且 prev/close 接近整数送转档（1.4~10，±4%）时把当日收益按该档
  还原（明细进 meta['splits'] 供复核），其余交易日收益为 raw close/prev close-1。
  当日 OHLC 比值同样对拆分免疫，直接取原始比值。局限照旧：这是启发式，不是真因子。
* 板块只按代码静态归类：主板（含原中小板）/ 创业板(300,301) / 科创板(688,689) /
  北交所(.BJ)。板块内再按日期套涨跌停阈值（10% / 创业板 2020-08-24 前10%后20% /
  科创20% / 北交所30%），阈值由回测脚本使用。
* 上市天数用 `instruments.listing_date` 对全交易日历（index_history 的 000001.SH
  日期序列，1990-12-19 起）计，而不是从 2005 面板起点计——否则 2005-01~2006-01
  会被误当成全市场「刚上市」。

产物 data/.scratch/k3/
---------------------
meta.json          dates / symbols / board / listing_date / splits / 口径说明
panel_ret.npy      float32 [T,S] 复权日收益（小数；缺失 NaN）
panel_amt.npy      float32 [T,S] 成交额
panel_oc.npy       float32 [T,S] open/close
panel_hc.npy       float32 [T,S] high/close
panel_lc.npy       float32 [T,S] low/close
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "k3"
OUT.mkdir(parents=True, exist_ok=True)

START = "2005-01-04"
SPLIT_RATIOS = (1.4, 1.5, 1.6, 1.8, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0)
SPLIT_TOL = 0.04


def board_of(symbol: str) -> int:
    """0 主板 / 1 创业板 / 2 科创板 / 3 北交所。"""
    if symbol.endswith(".BJ"):
        return 3
    code = symbol.split(".")[0]
    if code.startswith(("300", "301")):
        return 1
    if code.startswith(("688", "689")):
        return 2
    return 0


def load_main() -> pl.DataFrame:
    df = pl.read_parquet(
        str(ROOT / "data" / "kline_daily_enriched" / "*" / "part.parquet"),
        columns=["symbol", "date", "open", "high", "low", "close", "change_pct", "amount"],
    )
    df = df.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    df = df.filter(pl.col("date") >= START)
    return df


def load_gap(main_syms: set[str]) -> tuple[pl.DataFrame, list[dict]]:
    gap = pl.read_parquet(
        ROOT / "data" / "backfill_20261117" / "stock_gap_daily.parquet",
        columns=["symbol", "date", "open", "high", "low", "close", "amount"],
    )
    gap = gap.with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    gap = gap.filter(pl.col("date") >= START)
    gap = gap.filter(~pl.col("symbol").is_in(list(main_syms)))
    gap = gap.sort(["symbol", "date"])

    splits: list[dict] = []
    rows: list[tuple[str, str, float, float, float, float, float, float]] = []
    for (sym,), g in gap.group_by(["symbol"], maintain_order=True):
        c = g["close"].to_numpy().astype(float)
        o = g["open"].to_numpy().astype(float)
        h = g["high"].to_numpy().astype(float)
        lo = g["low"].to_numpy().astype(float)
        d = g["date"].to_list()
        a = g["amount"].to_numpy().astype(float)
        for i in range(len(c)):
            r = np.nan if i == 0 else c[i] / c[i - 1] - 1.0
            if i > 0:
                prev = c[i - 1]
                if r < -0.25 and prev > 0:
                    k = prev / c[i]
                    near = min(SPLIT_RATIOS, key=lambda x: abs(x - k))
                    if abs(near - k) / near <= SPLIT_TOL:
                        r = c[i] * near / prev - 1.0
                        splits.append({"symbol": sym, "date": d[i],
                                       "raw_ret": round(c[i] / prev - 1, 4), "ratio": near})
            rows.append((sym, d[i], r, a[i], o[i], h[i], lo[i], c[i]))
    gdf = pl.DataFrame(
        rows,
        schema={"symbol": pl.Utf8, "date": pl.Utf8, "change_pct": pl.Float64,
                "amount": pl.Float64, "open": pl.Float64, "high": pl.Float64,
                "low": pl.Float64, "close": pl.Float64},
        orient="row",
    )
    return gdf, splits


def main() -> None:
    main_df = load_main()
    main_syms = set(main_df["symbol"].unique().to_list())
    gap_df, splits = load_gap(main_syms)
    print(f"main rows={main_df.height:,} syms={len(main_syms)}  gap rows={gap_df.height:,} "
          f"syms={gap_df['symbol'].n_unique()} splits={len(splits)}")

    df = pl.concat([main_df, gap_df.select(main_df.columns)], how="vertical")
    dates = df["date"].unique().sort().to_list()
    syms = df["symbol"].unique().sort().to_list()
    didx = {d: i for i, d in enumerate(dates)}
    sidx = {s: i for i, s in enumerate(syms)}
    T, S = len(dates), len(syms)

    ret = np.full((T, S), np.nan, dtype=np.float32)
    amt = np.full((T, S), np.nan, dtype=np.float32)
    oc = np.full((T, S), np.nan, dtype=np.float32)
    hc = np.full((T, S), np.nan, dtype=np.float32)
    lc = np.full((T, S), np.nan, dtype=np.float32)

    r_i = np.fromiter((didx[d] for d in df["date"].to_list()), dtype=np.int32, count=df.height)
    s_i = np.fromiter((sidx[s] for s in df["symbol"].to_list()), dtype=np.int32, count=df.height)

    c = df["close"].to_numpy().astype(np.float64)
    o = df["open"].to_numpy().astype(np.float64)
    h = df["high"].to_numpy().astype(np.float64)
    lo = df["low"].to_numpy().astype(np.float64)
    ok = np.isfinite(c) & np.isfinite(o) & np.isfinite(h) & np.isfinite(lo) & (c > 0) & (o > 0) & (h > 0) & (lo > 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        oc_v = np.where(ok, o / c, np.nan)
        hc_v = np.where(ok, h / c, np.nan)
        lc_v = np.where(ok, lo / c, np.nan)
    # high/low 与 open/close 不自洽的行（数据脏点）整行作废，避免造出假形态
    consistent = ok & (h >= lo - 1e-9) & (h >= np.maximum(o, c) - 1e-9) & (lo <= np.minimum(o, c) + 1e-9)
    oc_v = np.where(consistent, oc_v, np.nan)
    hc_v = np.where(consistent, hc_v, np.nan)
    lc_v = np.where(consistent, lc_v, np.nan)

    ret_v = df["change_pct"].cast(pl.Float64).to_numpy()
    ret_v = np.where(consistent & np.isfinite(ret_v), ret_v, np.nan)
    ret[r_i, s_i] = ret_v.astype(np.float32)
    amt[r_i, s_i] = df["amount"].cast(pl.Float32).to_numpy()
    oc[r_i, s_i] = oc_v.astype(np.float32)
    hc[r_i, s_i] = hc_v.astype(np.float32)
    lc[r_i, s_i] = lc_v.astype(np.float32)

    # 上市日期（用于「上市满 250 交易日」过滤；null 的极少符号回退为面板首日）
    ins = pl.read_parquet(ROOT / "data" / "instruments" / "instruments.parquet",
                          columns=["symbol", "listing_date"])
    lmap = dict(zip(ins["symbol"].to_list(), ins["listing_date"].cast(pl.Utf8).to_list()))
    unknown = [s for s in syms if not lmap.get(s)]
    if unknown:
        print(f"listing_date 缺失 {len(unknown)} 只，回退面板首日: {unknown[:5]}")
    listing = {s: (lmap.get(s) or dates[0]) for s in syms}
    boards = [board_of(s) for s in syms]

    np.save(OUT / "panel_ret.npy", ret)
    np.save(OUT / "panel_amt.npy", amt)
    np.save(OUT / "panel_oc.npy", oc)
    np.save(OUT / "panel_hc.npy", hc)
    np.save(OUT / "panel_lc.npy", lc)
    meta = {
        "dates": dates, "symbols": syms, "boards": boards, "listing_date": listing,
        "start": START, "as_of": dates[-1], "splits": splits,
        "note": "ret 为复权日收益（gap 票按整数档拆分还原）；oc/hc/lc 为当日 open|high|low 除以 close 的比值（拆分/复权不变）",
    }
    (OUT / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    b = np.array(boards)
    for bid, name in enumerate(("主板", "创业板", "科创板", "北交所")):
        print(f"{name}: {int((b == bid).sum())} 只")
    valid = np.isfinite(ret)
    print(f"panel {T} dates x {S} syms, valid cells={int(valid.sum()):,}, "
          f"ret range [{np.nanmin(ret):.4f}, {np.nanmax(ret):.4f}] -> {OUT}")


if __name__ == "__main__":
    sys.exit(main())
