"""Same-script event study for 688218's 2026-12-17 pattern.

Script definition:
  - prior 5-session return >= +15%
  - prior 20-session return >= +20%
  - prior 120-session return <= -10%  (rebound inside a longer downtrend)
  - event-day return <= -3%
  - close in the bottom 35% of the day's range
  - volume >= 1.3x prior 20-day average
  - event-day high within +/-15% of MA120 (test of the long-term average)

Outputs forward 1/2/3-day returns, 3-day cumulative, min/max, path
classification, baseline comparison and concrete industry examples.
"""
from __future__ import annotations

import glob
import json
import math
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent


def load_all() -> pl.DataFrame:
    files = [f for f in sorted(glob.glob(str(ROOT / "data/kline_daily/date=*/part.parquet"))) if f.split("date=")[-1][:7] >= "2025-05"]
    frames = []
    for f in files:
        d = pl.read_parquet(f, columns=["symbol", "date", "open", "high", "low", "close", "volume"]).filter(
            ~pl.col("symbol").str.contains("BJ")
        )
        if d.height:
            frames.append(
                d.with_columns([pl.col(c).cast(pl.Float64) for c in ["open", "high", "low", "close", "volume"]])
            )
    df = pl.concat(frames).unique(subset=["symbol", "date"]).sort(["symbol", "date"])
    return df


def add_features(df: pl.DataFrame) -> pl.DataFrame:
    df = df.with_columns(
        [
            (pl.col("close") / pl.col("close").shift(1).over("symbol") - 1).alias("ret"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(6).over("symbol") - 1).alias("prior5"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(11).over("symbol") - 1).alias("prior10"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(21).over("symbol") - 1).alias("prior20"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(61).over("symbol") - 1).alias("prior60"),
            (pl.col("close").shift(1).over("symbol") / pl.col("close").shift(121).over("symbol") - 1).alias("prior120"),
            ((pl.col("close") - pl.col("low")) / (pl.col("high") - pl.col("low"))).alias("closepos"),
            (pl.col("high") / pl.col("close").rolling_mean(120).over("symbol") - 1).alias("high_vs_ma120"),
            (pl.col("close") / pl.col("close").rolling_mean(120).over("symbol") - 1).alias("close_vs_ma120"),
            (pl.col("volume") / pl.col("volume").shift(1).rolling_mean(20).over("symbol")).alias("vr20"),
        ]
    )
    # RSI14 (simple Wilder approximation per symbol via group-by apply is slow; use rolling mean gains/losses)
    df = df.with_columns(
        [
            (pl.col("close") - pl.col("close").shift(1).over("symbol")).alias("_ch"),
        ]
    )
    df = df.with_columns(
        [
            pl.when(pl.col("_ch") > 0).then(pl.col("_ch")).otherwise(0.0).alias("_gain"),
            pl.when(pl.col("_ch") < 0).then(-pl.col("_ch")).otherwise(0.0).alias("_loss"),
        ]
    )
    df = df.with_columns(
        [
            pl.col("_gain").rolling_mean(14).over("symbol").alias("_ag"),
            pl.col("_loss").rolling_mean(14).over("symbol").alias("_al"),
        ]
    )
    df = df.with_columns(
        (100 - 100 / (1 + pl.col("_ag") / pl.when(pl.col("_al") == 0).then(1e-9).otherwise(pl.col("_al")))).alias("rsi14")
    )

    for k in [1, 2, 3]:
        df = df.with_columns(
            [
                (pl.col("close").shift(-k).over("symbol") / pl.col("close").shift(-(k - 1)).over("symbol") - 1).alias(f"r{k}"),
                (pl.col("low").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"low{k}"),
                (pl.col("high").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"high{k}"),
                (pl.col("open").shift(-k).over("symbol") / pl.col("close") - 1).alias(f"open{k}"),
            ]
        )
    df = df.with_columns(
        [
            (pl.col("close").shift(-3).over("symbol") / pl.col("close") - 1).alias("cum3"),
            pl.min_horizontal([pl.col("low1"), pl.col("low2"), pl.col("low3")]).alias("min3"),
            pl.max_horizontal([pl.col("high1"), pl.col("high2"), pl.col("high3")]).alias("max3"),
            ((pl.col("r1") < 0).cast(pl.Int8) + (pl.col("r2") < 0).cast(pl.Int8) + (pl.col("r3") < 0).cast(pl.Int8)).alias("down_days"),
        ]
    )
    return df


def enrich_path(df: pl.DataFrame) -> pl.DataFrame:
    # Mutually exclusive path buckets
    df = df.with_columns(
        [
            (pl.col("min3") <= -0.08).alias("is_crash"),
            (pl.col("r1") >= 0.05).alias("is_rip1"),
            (pl.col("r1") <= -0.05).alias("is_drop1"),
            ((pl.col("max3") - pl.col("min3")) <= 0.05).alias("is_narrow"),
        ]
    )
    df = df.with_columns(
        pl.when(pl.col("is_crash"))
        .then(pl.lit("急跌"))
        .when((pl.col("cum3") <= -0.03) & (pl.col("down_days") >= 2))
        .then(pl.lit("连续阴跌"))
        .when((pl.col("cum3") >= 0.03) | (pl.col("max3") >= 0.05))
        .then(pl.lit("反弹/修复"))
        .otherwise(pl.lit("震荡/其他"))
        .alias("path_class")
    )
    return df


def summarize(ev: pl.DataFrame) -> dict:
    out = {"n": ev.height, "symbols": ev["symbol"].n_unique()}
    if ev.height == 0:
        return out
    for col in ["r1", "r2", "r3", "cum3", "min3", "max3", "low1", "high1"]:
        s = ev[col].drop_nans()
        out[col] = {
            "median": round(float(s.median()), 4),
            "mean": round(float(s.mean()), 4),
            "p10": round(float(s.quantile(0.10)), 4),
            "p25": round(float(s.quantile(0.25)), 4),
            "p75": round(float(s.quantile(0.75)), 4),
            "p90": round(float(s.quantile(0.90)), 4),
        }
    for th in [-0.03, -0.05, -0.08, -0.10, -0.15]:
        out[f"p_cum3_le_{th:.0%}"] = round(float((ev["cum3"] <= th).mean()), 3)
    for th in [0.03, 0.05, 0.08]:
        out[f"p_cum3_ge_{th:.0%}"] = round(float((ev["cum3"] >= th).mean()), 3)
    out["p_3consecutive_down"] = round(float((ev["down_days"] == 3).mean()), 3)
    out["p_any_day_drop_5"] = round(float(((ev["r1"] <= -0.05) | (ev["r2"] <= -0.05) | (ev["r3"] <= -0.05)).mean()), 3)
    out["p_any_day_drop_7"] = round(float(((ev["r1"] <= -0.07) | (ev["r2"] <= -0.07) | (ev["r3"] <= -0.07)).mean()), 3)
    # Next-day specific probabilities (r1 = next close vs event close; low1/high1/open1 vs event close)
    out["p_r1_lt_0"] = round(float((ev["r1"] < 0).mean()), 3)
    for th in [-0.02, -0.03, -0.05, -0.07]:
        out[f"p_r1_le_{th:.0%}"] = round(float((ev["r1"] <= th).mean()), 3)
    for th in [0.02, 0.03, 0.05]:
        out[f"p_r1_ge_{th:.0%}"] = round(float((ev["r1"] >= th).mean()), 3)
    for th in [-0.01, -0.02, -0.04, -0.05, -0.06, -0.08]:
        out[f"p_low1_le_{th:.0%}"] = round(float((ev["low1"] <= th).mean()), 3)
    for th in [0.01, 0.02, 0.04, 0.05, 0.06]:
        out[f"p_high1_ge_{th:.0%}"] = round(float((ev["high1"] >= th).mean()), 3)
    out["p_open1_lt_0"] = round(float((ev["open1"] < 0).mean()), 3)
    for th in [-0.01, -0.02]:
        out[f"p_open1_le_{th:.0%}"] = round(float((ev["open1"] <= th).mean()), 3)
    for th in [0.01, 0.02]:
        out[f"p_open1_ge_{th:.0%}"] = round(float((ev["open1"] >= th).mean()), 3)
    out["p_min3_le_-8"] = round(float((ev["min3"] <= -0.08).mean()), 3)
    out["p_min3_le_-10"] = round(float((ev["min3"] <= -0.10).mean()), 3)
    out["p_max3_ge_5"] = round(float((ev["max3"] >= 0.05).mean()), 3)
    out["p_max3_ge_8"] = round(float((ev["max3"] >= 0.08).mean()), 3)
    out["p_narrow_5"] = round(float(((ev["max3"] - ev["min3"]) <= 0.05).mean()), 3)
    out["p_open1_gap_down_2"] = round(float((ev["open1"] <= -0.02).mean()), 3)
    vc = ev["path_class"].value_counts().sort("count", descending=True).to_dicts()
    out["path_class"] = {r["path_class"]: round(r["count"] / ev.height, 3) for r in vc}
    return out


def main() -> None:
    df = enrich_path(add_features(load_all()))
    # market equal-weight 3-day benchmark by event date
    mkt = df.group_by("date").agg(pl.col("cum3").mean().alias("mkt_cum3"))
    df = df.join(mkt, on="date", how="left").with_columns((pl.col("cum3") - pl.col("mkt_cum3")).alias("excess3"))

    # exclude ST / delisting-risk names and require a full 120-session warm-up
    inst = pl.read_parquet(ROOT / "data/instruments/instruments.parquet", columns=["symbol", "name"])
    df = df.join(inst, on="symbol", how="left").filter(
        ~pl.col("name").fill_null("").str.contains("ST|退")
    )
    fwd_ok = (pl.col("cum3").is_finite()) & (pl.col("min3").is_finite()) & (pl.col("max3").is_finite()) & pl.col("prior120").is_not_null()
    base = df.filter(fwd_ok)
    print("base rows", base.height, "dates", base["date"].min(), base["date"].max())

    # event definitions
    cond_A = (pl.col("prior5") >= 0.15) & (pl.col("ret") <= -0.03) & (pl.col("closepos") <= 0.35) & (pl.col("vr20") >= 1.2)
    cond_B = cond_A & (pl.col("prior20") >= 0.20) & (pl.col("vr20") >= 1.3)
    cond_C = (
        cond_B
        & (pl.col("prior120") <= -0.10)
        & (pl.col("high_vs_ma120") >= -0.02)
        & (pl.col("high_vs_ma120") <= 0.15)
    )
    cond_C_open = (
        cond_B
        & (pl.col("prior120") <= -0.10)
        & (pl.col("high_vs_ma120") >= -0.05)
        & (pl.col("high_vs_ma120") <= 0.20)
    )
    groups = {
        "baseline_all": base,
        "A_surge_then_drop": base.filter(cond_A),
        "B_surge20_then_drop": base.filter(cond_B),
        "C_rebound_ma120_fail": base.filter(cond_C),
        "C_wide": base.filter(cond_C_open),
    }
    # 2026 only
    groups["C_2026"] = groups["C_rebound_ma120_fail"].filter(pl.col("date") >= pl.lit("2026-01-01").str.to_date())

    out = {}
    for k, ev in groups.items():
        out[k] = summarize(ev)
        out[k]["median_excess3"] = round(float(ev["excess3"].median()), 4) if k != "baseline_all" else 0.0
    # baseline probability for reference on random days is too broad with overlapping; sample every 10th row
    rng = base.with_row_index().filter((pl.col("index") % 10) == 0)
    out["baseline_random_sample"] = summarize(rng)

    # industry events
    cons = json.loads((HERE / "board_constituents.json").read_text(encoding="utf-8"))["data"]["diff"]
    board_codes = [x["f12"] for x in cons]
    code_to_name = {x["f12"]: x["f14"] for x in cons}
    try:
        inst = pl.read_parquet(ROOT / "data/instruments/instruments.parquet", columns=["code", "name"]).to_dicts()
        for x in inst:
            code_to_name.setdefault(str(x["code"]), x["name"])
    except Exception:
        pass
    def sym(code: str) -> str:
        if code.startswith("6"):
            return code + ".SH"
        if code.startswith(("0", "3")):
            return code + ".SZ"
        return code + ".BJ" if code.startswith(("4", "8", "920")) else code
    ind_syms = [sym(c) for c in board_codes]
    ind = groups["C_rebound_ma120_fail"].filter(pl.col("symbol").is_in(ind_syms))
    out["industry_C"] = summarize(ind)
    ind_wide = groups["B_surge20_then_drop"].filter(pl.col("symbol").is_in(ind_syms))
    out["industry_B"] = summarize(ind_wide)

    # concrete examples: latest 12 industry B events, then latest 12 all-market C events
    cols = ["date", "symbol", "prior5", "prior10", "prior20", "prior60", "prior120", "ret", "closepos", "vr20", "high_vs_ma120", "rsi14", "open1", "high1", "low1", "r1", "r2", "r3", "cum3", "min3", "max3", "path_class"]
    def to_rows(ev: pl.DataFrame, limit: int = 12) -> list[dict]:
        rows = ev.sort("date", descending=True).head(limit).select(cols + ["excess3"]).to_dicts()
        for r in rows:
            r["date"] = str(r["date"])
            r["name"] = code_to_name.get(r["symbol"].split(".")[0], "")
            for c in ["prior5", "prior10", "prior20", "prior60", "prior120", "ret", "closepos", "high_vs_ma120", "open1", "high1", "low1", "r1", "r2", "r3", "cum3", "min3", "max3", "excess3"]:
                if isinstance(r[c], float):
                    r[c] = round(r[c] * 100, 2)
            r["vr20"] = round(r["vr20"], 2)
            r["rsi14"] = round(r["rsi14"], 1)
        return rows
    out["industry_B_examples"] = to_rows(ind_wide, 15)
    out["all_C_examples"] = to_rows(groups["C_rebound_ma120_fail"], 15)

    # similarity to 688218 (target features at 2026-12-17)
    target = {
        "prior5": 0.1977, "prior10": 0.2288, "prior20": 0.2438, "prior60": -0.0807, "prior120": -0.2765,
        "ret": -0.0397, "closepos": 0.131, "vr20": 1.51, "high_vs_ma120": 0.002, "rsi14": 68.0,
    }
    feats = list(target.keys())
    ev = groups["C_wide"].with_columns([((pl.col(f) - target[f]) / (pl.col(f).std() + 1e-9)).alias(f"_z_{f}") for f in feats])
    dist_expr = sum((pl.col(f"_z_{f}") ** 2) for f in feats)
    ev = ev.with_columns(dist_expr.sqrt().alias("similarity_dist")).sort("similarity_dist").head(12)
    sim = ev.select(cols + ["excess3", "similarity_dist"]).to_dicts()
    for r in sim:
        r["date"] = str(r["date"])
        r["name"] = code_to_name.get(r["symbol"].split(".")[0], "")
        for c in ["prior5", "prior10", "prior20", "prior60", "prior120", "ret", "closepos", "high_vs_ma120", "open1", "high1", "low1", "r1", "r2", "r3", "cum3", "min3", "max3", "excess3"]:
            if isinstance(r[c], float):
                r[c] = round(r[c] * 100, 2)
        r["vr20"] = round(r["vr20"], 2)
        r["rsi14"] = round(r["rsi14"], 1)
        r["similarity_dist"] = round(r["similarity_dist"], 3)
    out["similar_examples"] = sim

    (HERE / "script_summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    # save event csv for audit
    groups["C_rebound_ma120_fail"].select(cols + ["excess3"]).write_csv(HERE / "script_events_C.csv")
    groups["B_surge20_then_drop"].select(cols + ["excess3"]).write_csv(HERE / "script_events_B.csv")
    ind_wide.select(cols + ["excess3"]).write_csv(HERE / "script_events_industry_B.csv")

    print(json.dumps({k: v for k, v in out.items() if k not in ["industry_B_examples", "all_C_examples", "similar_examples"]}, ensure_ascii=False, indent=1, default=str)[:6000])


if __name__ == "__main__":
    main()
