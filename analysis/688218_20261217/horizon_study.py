"""Forward 5-day and 10-day return study for the 688218 same-script events."""
from __future__ import annotations

import glob
import json
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent


def load_all() -> pl.DataFrame:
    files = [f for f in sorted(glob.glob(str(ROOT / "data/kline_daily/date=*/part.parquet"))) if f.split("date=")[-1][:7] >= "2025-05"]
    frames = []
    for f in files:
        d = pl.read_parquet(f, columns=["symbol", "date", "open", "high", "low", "close", "volume"]).filter(~pl.col("symbol").str.contains("BJ"))
        if d.height:
            frames.append(d.with_columns([pl.col(c).cast(pl.Float64) for c in ["open", "high", "low", "close", "volume"]]))
    return pl.concat(frames).unique(subset=["symbol", "date"]).sort(["symbol", "date"])


def add_features(df: pl.DataFrame) -> pl.DataFrame:
    df = df.with_columns(
        [
            (pl.col("close") / pl.col("close").shift(1).over("symbol") - 1).alias("ret"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(6).over("symbol") - 1).alias("prior5"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(21).over("symbol") - 1).alias("prior20"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(121).over("symbol") - 1).alias("prior120"),
            ((pl.col("close") - pl.col("low")) / (pl.col("high") - pl.col("low"))).alias("closepos"),
            (pl.col("high") / pl.col("close").rolling_mean(120).over("symbol") - 1).alias("high_vs_ma120"),
            (pl.col("volume") / pl.col("volume").shift(1).rolling_mean(20).over("symbol")).alias("vr20"),
        ]
    )
    for k in range(1, 11):
        df = df.with_columns(
            [
                (pl.col("close").shift(-k).over("symbol") / pl.col("close").shift(-(k - 1)).over("symbol") - 1).alias(f"r{k}"),
                (pl.col("low").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"low{k}"),
                (pl.col("high").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"high{k}"),
            ]
        )
    df = df.with_columns(
        [
            *[(pl.col("close").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"cum{k}") for k in range(1, 11)],
            pl.min_horizontal([pl.col(f"low{k}") for k in range(1, 6)]).alias("min5"),
            pl.max_horizontal([pl.col(f"high{k}") for k in range(1, 6)]).alias("max5"),
            pl.min_horizontal([pl.col(f"low{k}") for k in range(1, 11)]).alias("min10"),
            pl.max_horizontal([pl.col(f"high{k}") for k in range(1, 11)]).alias("max10"),
            pl.sum_horizontal([(pl.col(f"r{k}") < 0).cast(pl.Int8) for k in range(1, 6)]).alias("down5"),
            pl.sum_horizontal([(pl.col(f"r{k}") < 0).cast(pl.Int8) for k in range(1, 11)]).alias("down10"),
        ]
    )
    return df


def summarize(ev: pl.DataFrame, h: int, crash_th: float, rebound_th: float) -> dict:
    out = {"n": ev.height, "symbols": ev["symbol"].n_unique()}
    if ev.height == 0:
        return out
    cum, mn, mx, down = f"cum{h}", f"min{h}", f"max{h}", f"down{h}"
    for col in [cum, mn, mx, "excess" + str(h)]:
        if col not in ev.columns:
            continue
        s = ev[col].drop_nans()
        out[col] = {
            "median": round(float(s.median()), 4), "mean": round(float(s.mean()), 4),
            "p10": round(float(s.quantile(0.10)), 4), "p25": round(float(s.quantile(0.25)), 4),
            "p75": round(float(s.quantile(0.75)), 4), "p90": round(float(s.quantile(0.90)), 4),
        }
    for th in [-0.03, -0.05, -0.08, -0.10, -0.15]:
        out[f"p_cum_le_{th:.0%}"] = round(float((ev[cum] <= th).mean()), 3)
    for th in [0.03, 0.05, 0.08, 0.10]:
        out[f"p_cum_ge_{th:.0%}"] = round(float((ev[cum] >= th).mean()), 3)
    for th in [-0.08, -0.10, -0.15]:
        out[f"p_min_le_{th:.0%}"] = round(float((ev[mn] <= th).mean()), 3)
    for th in [0.05, 0.08, 0.10]:
        out[f"p_max_ge_{th:.0%}"] = round(float((ev[mx] >= th).mean()), 3)
    # path classes
    if h == 5:
        cls = (
            pl.when(pl.col("min5") <= -0.08).then(pl.lit("急跌"))
            .when((pl.col("cum5") <= -0.03) & (pl.col("down5") >= 3)).then(pl.lit("连续阴跌"))
            .when((pl.col("cum5") >= 0.03) | (pl.col("max5") >= 0.05)).then(pl.lit("反弹/修复"))
            .otherwise(pl.lit("震荡/其他")).alias("path_class")
        )
    else:
        cls = (
            pl.when(pl.col("min10") <= -0.10).then(pl.lit("急跌"))
            .when((pl.col("cum10") <= -0.03) & (pl.col("down10") >= 5)).then(pl.lit("连续阴跌"))
            .when((pl.col("cum10") >= 0.05) | (pl.col("max10") >= 0.08)).then(pl.lit("反弹/修复"))
            .otherwise(pl.lit("震荡/其他")).alias("path_class")
        )
    ev = ev.with_columns(cls)
    vc = ev["path_class"].value_counts().to_dicts()
    out["path_class"] = {r["path_class"]: round(r["count"] / ev.height, 3) for r in vc}
    # median day-by-day path
    out["daily_medians"] = [round(float(ev[f"r{k}"].median()), 4) for k in range(1, h + 1)]
    out["cum_medians_by_day"] = [round(float(ev[f"cum{k}"].median()), 4) for k in range(1, h + 1)]
    return out


def main() -> None:
    df = load_all()
    inst = pl.read_parquet(ROOT / "data/instruments/instruments.parquet", columns=["symbol", "name"])
    df = add_features(df).join(inst, on="symbol", how="left").filter(~pl.col("name").fill_null("").str.contains("ST|退"))
    # market benchmark by date
    mkt5 = df.group_by("date").agg(pl.col("cum5").mean().alias("mkt5"))
    mkt10 = df.group_by("date").agg(pl.col("cum10").mean().alias("mkt10"))
    df = df.join(mkt5, on="date", how="left").join(mkt10, on="date", how="left")
    df = df.with_columns([(pl.col("cum5") - pl.col("mkt5")).alias("excess5"), (pl.col("cum10") - pl.col("mkt10")).alias("excess10")])

    base5 = df.filter(pl.col("cum5").is_finite() & pl.col("min5").is_finite() & pl.col("max5").is_finite() & pl.col("prior120").is_not_null())
    base10 = df.filter(pl.col("cum10").is_finite() & pl.col("min10").is_finite() & pl.col("max10").is_finite() & pl.col("prior120").is_not_null())
    cond_C = (
        (pl.col("prior5") >= 0.15) & (pl.col("prior20") >= 0.20) & (pl.col("prior120") <= -0.10)
        & (pl.col("ret") <= -0.03) & (pl.col("closepos") <= 0.35) & (pl.col("vr20") >= 1.3)
        & (pl.col("high_vs_ma120") >= -0.02) & (pl.col("high_vs_ma120") <= 0.15)
    )
    cond_B = (pl.col("prior5") >= 0.15) & (pl.col("prior20") >= 0.20) & (pl.col("ret") <= -0.03) & (pl.col("closepos") <= 0.35) & (pl.col("vr20") >= 1.3)
    cons = json.loads((HERE / "board_constituents.json").read_text(encoding="utf-8"))["data"]["diff"]
    flags = {"6": "SH", "0": "SZ", "3": "SZ", "4": "BJ", "8": "BJ", "9": "BJ"}
    def sym(code: str) -> str:
        if code.startswith("6"):
            return code + ".SH"
        if code.startswith(("0", "3")):
            return code + ".SZ"
        return code + ".BJ"
    ind_syms = [sym(x["f12"]) for x in cons]
    C5 = base5.filter(cond_C)
    C10 = base10.filter(cond_C)
    B5 = base5.filter(cond_B)
    B10 = base10.filter(cond_B)
    IB5 = B5.filter(pl.col("symbol").is_in(ind_syms))
    IB10 = B10.filter(pl.col("symbol").is_in(ind_syms))

    sample5 = base5.with_row_index().filter((pl.col("index") % 10) == 0)
    sample10 = base10.with_row_index().filter((pl.col("index") % 10) == 0)

    out = {
        "C5": summarize(C5, 5, 0.08, 0.05), "C10": summarize(C10, 10, 0.10, 0.08),
        "B5": summarize(B5, 5, 0.08, 0.05), "B10": summarize(B10, 10, 0.10, 0.08),
        "industry_B5": summarize(IB5, 5, 0.08, 0.05), "industry_B10": summarize(IB10, 10, 0.10, 0.08),
        "baseline5": summarize(sample5, 5, 0.08, 0.05), "baseline10": summarize(sample10, 10, 0.10, 0.08),
    }
    for k, ev in [("C5", C5), ("C10", C10), ("B5", B5), ("B10", B10)]:
        out[k]["date_min"] = str(ev["date"].min())
        out[k]["date_max"] = str(ev["date"].max())

    # Save C5/C10 event details
    keep = ["date", "symbol", "prior5", "prior20", "prior120", "ret", "closepos", "vr20", "high_vs_ma120",
            "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10", "cum5", "cum10", "min5", "max5", "min10", "max10", "down5", "down10"]
    C5.select(keep).write_csv(HERE / "horizon_C5.csv")
    C10.select(keep).write_csv(HERE / "horizon_C10.csv")
    # Add path classes for saved files
    (HERE / "horizon_summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk not in ["daily_medians", "cum_medians_by_day"]} for k, v in out.items()}, ensure_ascii=False, indent=1, default=str)[:8000])


if __name__ == "__main__":
    main()
