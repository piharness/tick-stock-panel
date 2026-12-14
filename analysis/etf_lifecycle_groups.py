"""把 793 只 ETF 按「同一指数」折叠成组，并算组内成本可比项。

产出 `data/etf_lifecycle/groups.json`，供 /etf-lifecycle 的折叠视图使用。
口径：
  - 组 = `theme_of(name)`（剥掉 ETF/LOF/指数 与管理人后缀，剩下的就是标的指数名）
  - 代表 = 近 20 日日均成交额最大者（不用单日额，避免被某天放量带偏）
  - 成交额 = close × volume(股)，与 kline_etf_enriched 的 amount 同量级（已核对 510300.SH）
  - 跟踪偏差 te_bp = 250 日内相对组内代表的**日收益差**标准差（bp），不是年化
  - spread_60d_bp = 组内 60 日收益的极差（bp）——「同指数不同 ETF 差多少」的直接度量
  - fee_rate / scale 本地暂无数据源，字段保留为 null（前端留槽，补源后自动亮）
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))
sys.path.insert(0, str(ROOT / "backend"))
from app.services.etf_adjust import load_adjusted  # noqa: E402
from etf_lifecycle import EXCLUDE, category_of, theme_of  # noqa: E402

DAILY = ROOT / "data" / "etf_lifecycle" / "daily.parquet"
META = ROOT / "data" / "instruments_etf" / "instruments_etf.parquet"
OUT = ROOT / "data" / "etf_lifecycle" / "groups.json"
TE_WINDOW = 250
MIN_BARS = 500


def load() -> pl.DataFrame:
    meta = pl.read_parquet(META)
    meta = meta.filter(~pl.col("name").str.contains(EXCLUDE))
    meta = meta.with_columns(
        pl.col("name").map_elements(theme_of, return_dtype=pl.Utf8).alias("theme"))
    meta = meta.with_columns(
        pl.col("theme").map_elements(category_of, return_dtype=pl.Utf8).alias("category"))
    df = load_adjusted(ROOT / "data").filter((pl.col("close") > 0) & (pl.col("volume") > 0))
    cnt = df.group_by("symbol").agg(pl.len().alias("bars")).filter(pl.col("bars") >= MIN_BARS)
    df = df.join(cnt.select("symbol"), on="symbol").join(meta, on="symbol", how="inner")
    df = df.with_columns((pl.col("close") * pl.col("volume")).alias("amount"))
    return df.sort(["symbol", "date"])


def build_payload() -> dict:
    df = load()
    as_of = df["date"].max()

    # 每只标的的末值：20 日均额、当日额、60 日收益、距低点、回撤
    feat = (df.group_by("symbol")
            .agg(pl.col("amount").tail(20).mean().alias("amount_20d"),
                 pl.col("amount").last().alias("amount_today"),
                 pl.col("close").last().alias("last"),
                 (pl.col("close").last() / pl.col("close").tail(61).first() - 1).alias("ret_60d"),
                 pl.col("close").tail(250).min().alias("lo250"),
                 pl.col("close").tail(250).max().alias("hi250"),
                 pl.len().alias("bars"),
                 pl.col("name").last(), pl.col("theme").last(), pl.col("category").last()))
    feat = feat.with_columns(
        (pl.col("last") / pl.col("lo250") - 1).alias("dist_from_low"),
        (pl.col("last") / pl.col("hi250") - 1).alias("drawdown"))

    groups = []
    for (theme,), sub in feat.group_by(["theme"], maintain_order=True):
        if theme is None or sub.height < 2:
            continue
        syms = sub["symbol"].to_list()
        leader = sub.sort("amount_20d", descending=True)["symbol"][0]
        px = (df.filter(pl.col("symbol").is_in(syms))
              .select(["symbol", "date", "close"]).sort(["symbol", "date"]))
        px = px.with_columns((pl.col("close") / pl.col("close").shift(1).over("symbol") - 1).alias("r"))
        lead = px.filter(pl.col("symbol") == leader).select(["date", pl.col("r").alias("rl")])
        te = {}
        for s in syms:
            j = px.filter(pl.col("symbol") == s).select(["date", "r"]).join(lead, on="date", how="inner")
            j = j.drop_nulls().tail(TE_WINDOW)
            # 稳健离散度（MAD→σ）：标准差会被除息跳空和无成交日放大
            dev = (j["r"] - j["rl"]).to_numpy()
            if j.height >= 60:
                mad = float(np.median(np.abs(dev - np.median(dev))))
                te[s] = round(mad * 1.4826 * 1e4, 2)
            else:
                te[s] = None

        members = []
        for row in sub.iter_rows(named=True):
            members.append({
                "symbol": row["symbol"], "name": row["name"],
                "amount_20d": round(float(row["amount_20d"]), 0),
                "amount_today": round(float(row["amount_today"]), 0),
                "ret_60d": round(float(row["ret_60d"]), 4) if row["ret_60d"] is not None else None,
                "dist_from_low": round(float(row["dist_from_low"]), 4),
                "drawdown": round(float(row["drawdown"]), 4),
                "te_bp": te.get(row["symbol"]),  # 稳健 σ（MAD），非年化
                "bars": int(row["bars"]),
                "is_leader": row["symbol"] == leader,
                "fee_rate": None,   # 待补数据源
                "scale": None,      # 待补数据源
            })
        members.sort(key=lambda m: -m["amount_20d"])
        r60 = [m["ret_60d"] for m in members if m["ret_60d"] is not None]
        tes = [m["te_bp"] for m in members if m["te_bp"] is not None and not m["is_leader"]]
        groups.append({
            "theme": theme,
            "category": sub["category"][0],
            "n": sub.height,
            "leader": leader,
            "leader_name": members[0]["name"],
            "amount_20d": members[0]["amount_20d"],
            "spread_60d_bp": round((max(r60) - min(r60)) * 1e4, 1) if len(r60) >= 2 else None,
            "te_median_bp": round(float(sorted(tes)[len(tes) // 2]), 2) if tes else None,
            "members": members,
        })

    groups.sort(key=lambda g: (-g["amount_20d"], -g["n"]))
    single = int(feat.filter(pl.col("theme").is_not_null()).group_by("theme").len().filter(
        pl.col("len") == 1).height)

    spreads = sorted([g["spread_60d_bp"] for g in groups if g["spread_60d_bp"] is not None])
    tes = sorted([g["te_median_bp"] for g in groups if g["te_median_bp"] is not None])
    payload = {
        "as_of": as_of,
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "cost_note": "费率与规模本地暂无数据源；fee_rate/scale 留 null，补源后无需改前端",
        "summary": {
            "etfs": int(feat.height), "groups": len(groups), "singletons": single,
            "max_group": max(g["n"] for g in groups),
            "spread_60d_median_bp": round(spreads[len(spreads) // 2], 1) if spreads else None,
            "spread_60d_p90_bp": round(spreads[int(len(spreads) * 0.9)], 1) if spreads else None,
            "te_median_bp": round(tes[len(tes) // 2], 2) if tes else None,
        },
        "groups": groups,
    }
    return payload


def _report(payload: dict) -> None:
    s = payload["summary"]
    as_of = payload["as_of"]
    print(f"as_of={as_of}  {s['etfs']} 只 → {s['groups']} 组（单只成组 {s['singletons']}），"
          f"最大组 {s['max_group']} 只")
    print(f"组内 60 日收益极差：中位 {s['spread_60d_median_bp']}bp，p90 {s['spread_60d_p90_bp']}bp")
    print(f"组内跟踪偏差（vs 龙头）中位 {s['te_median_bp']}bp/日")
    print("\n最大 8 组：")
    for g in payload["groups"][:8]:
        print(f"  {g['theme']:<10} {g['n']:>3} 只  额 {g['amount_20d']/1e8:>7.2f}亿  "
              f"极差 {g['spread_60d_bp']:>7}bp  TE {g['te_median_bp']:>6}bp/日  {g['leader_name']}")


def main() -> None:
    payload = build_payload()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    _report(payload)


if __name__ == "__main__":
    main()
