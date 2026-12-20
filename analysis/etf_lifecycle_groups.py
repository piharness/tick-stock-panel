"""把当前可判 ETF 按「同一指数」折叠成组，并算组内成本可比项。

产出 `data/etf_lifecycle/groups.json`，供 /etf-lifecycle 的折叠视图使用。
口径：
  - 组 = `theme_of(name)`（剥掉 ETF/LOF/指数 与管理人后缀，剩下的就是标的指数名）
  - 代表 = 近 20 日日均成交额最大者（不用单日额，避免被某天放量带偏）
  - 成交额 = close × volume(股)，与 kline_etf_enriched 的 amount 同量级（已核对 510300.SH）
  - 跟踪偏差 te_bp = 250 日内相对组内代表的**日收益差**标准差（bp），不是年化
  - spread_60d_bp = 组内 60 日收益的极差（bp）——「同指数不同 ETF 差多少」的直接度量
  - 费率 = 管理费 + 托管费（年化；`analysis/_fetch_etf_fees.py` 缓存 fees.json）；
    规模 = 最新份额 × 最新不复权收盘（份额来自 etf_shares，通常滞后几天）；
    份额变化 = 最新份额 / 20 个披露日前份额 - 1；缺失一律 null，不补 0。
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
from app.services.etf_adjust import load_adjusted
from etf_lifecycle import EXCLUDE, category_of, theme_of

DAILY = ROOT / "data" / "etf_lifecycle" / "daily.parquet"
META = ROOT / "data" / "instruments_etf" / "instruments_etf.parquet"
SHARES = ROOT / "data" / "etf_shares" / "etf_shares.parquet"
FEES = ROOT / "data" / "etf_lifecycle" / "fees.json"
OUT = ROOT / "data" / "etf_lifecycle" / "groups.json"
TE_WINDOW = 250
MIN_BARS = 500


def _load_fees() -> tuple[dict[str, float | None], str | None]:
    """读取天天基金费率缓存；缺失/损坏时全 null，不臆造。"""
    if not FEES.exists():
        return {}, None
    try:
        payload = json.loads(FEES.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}, None
    funds = payload.get("funds", {})
    return (
        {sym: row.get("fee_rate") for sym, row in funds.items()},
        str(payload.get("updated_at") or "") or None,
    )


def _load_share_metrics(as_of: str) -> tuple[dict[str, float | None], dict[str, float | None], str | None]:
    """返回 (scale, share_chg20_pct, shares_as_of)。

    scale 的收盘用不复权 daily 的 as_of 日（与份额同日不可得时用最新可得份额，
    并在 groups.shares_as_of 标明）；份额变化用 20 个**披露日**，不是 20 个自然日。
    """
    if not SHARES.exists():
        return {}, {}, None
    sh = pl.read_parquet(SHARES)
    if sh.height == 0 or "date" not in sh.columns:
        return {}, {}, None
    sh = (sh.filter(pl.col("date") <= pl.lit(as_of).str.to_date())
          .sort(["symbol", "date"]))
    if sh.height == 0:
        return {}, {}, None
    shares_as_of = str(sh["date"].max())
    sh = sh.with_columns(pl.col("shares").shift(20).over("symbol").alias("shares_20d_ago"))
    latest_sh = sh.group_by("symbol").tail(1)
    raw = pl.read_parquet(DAILY).select(["symbol", "date", "close"])
    raw = raw.filter(pl.col("date") <= as_of).sort(["symbol", "date"])
    latest_px = raw.group_by("symbol").tail(1).select(["symbol", pl.col("close").alias("raw_close")])
    joined = latest_sh.join(latest_px, on="symbol", how="left")
    scale: dict[str, float | None] = {}
    chg: dict[str, float | None] = {}
    for row in joined.iter_rows(named=True):
        sym = row["symbol"]
        sh_now = row["shares"]
        px = row["raw_close"]
        scale[sym] = (
            round(float(sh_now) * float(px), 0)
            if sh_now is not None and px is not None and px > 0 else None
        )
        prev = row["shares_20d_ago"]
        chg[sym] = (
            round(float(sh_now) / float(prev) - 1, 4)
            if sh_now is not None and prev not in (None, 0) else None
        )
    return scale, chg, shares_as_of


def _latest_symbols() -> set[str]:
    """与 latest.json 同一批标的（含低波动/数据停更过滤）；避免 two producers 各自算一遍。"""
    path = OUT.parent / "latest.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    return {str(it["symbol"]) for it in payload.get("items", []) if it.get("symbol")}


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
    latest = _latest_symbols()
    if latest:
        df = df.filter(pl.col("symbol").is_in(latest))
    df = df.with_columns((pl.col("close") * pl.col("volume")).alias("amount"))
    return df.sort(["symbol", "date"])


def build_payload() -> dict:
    df = load()
    as_of = df["date"].max()
    fee_map, fee_as_of = _load_fees()
    scale_map, share_chg_map, shares_as_of = _load_share_metrics(as_of)

    # 每只标的的末值：20 日均额、当日额、60 日收益、距低点、回撤
    feat = (df.group_by("symbol")
            .agg(pl.col("amount").tail(20).mean().alias("amount_20d"),
                 pl.col("amount").last().alias("amount_today"),
                 pl.col("close").last().alias("last"),
                 (pl.col("close").last() / pl.col("close").tail(61).first() - 1).alias("ret_60d"),
                 pl.col("close").tail(250).min().alias("lo250"),
                 pl.col("close").tail(250).max().alias("hi250"),
                 pl.len().alias("bars"),
                 pl.col("date").last().alias("last_date"),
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
                "last_date": row["last_date"],
                "data_stale": row["last_date"] < as_of,
                "is_leader": row["symbol"] == leader,
                "fee_rate": fee_map.get(row["symbol"]),
                "scale": scale_map.get(row["symbol"]),
                "share_chg20_pct": share_chg_map.get(row["symbol"]),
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
    fee_covered = sum(
        1 for g in groups for m in g["members"] if m["fee_rate"] is not None
    )
    scale_covered = sum(
        1 for g in groups for m in g["members"] if m["scale"] is not None
    )
    payload = {
        "as_of": as_of,
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "shares_as_of": shares_as_of,
        "fee_as_of": fee_as_of,
        "members": sum(g["n"] for g in groups),
        "cost_note": (
            "规模 = 最新份额 × 最新不复权收盘（份额源 etf_shares，按 shares_as_of）；"
            "份额变化 = 最新份额 / 20 个披露日前 - 1；"
            "费率 = 管理费 + 托管费（年化，源 fundf10.eastmoney.com/jbgk，缓存 fees.json）；"
            "缺失显示 —，不补 0"
        ),
        "summary": {
            "etfs": int(feat.height), "groups": len(groups), "singletons": single,
            "members": sum(g["n"] for g in groups),
            "max_group": max(g["n"] for g in groups),
            "spread_60d_median_bp": round(spreads[len(spreads) // 2], 1) if spreads else None,
            "spread_60d_p90_bp": round(spreads[int(len(spreads) * 0.9)], 1) if spreads else None,
            "te_median_bp": round(tes[len(tes) // 2], 2) if tes else None,
            "fee_covered": fee_covered,
            "scale_covered": scale_covered,
            "shares_as_of": shares_as_of,
            "data_stale": sum(1 for g in groups for m in g["members"] if m["data_stale"]),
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
    print(f"成本覆盖：成员 费率 {s.get('fee_covered')}/{s.get('members')}，规模 {s.get('scale_covered')}/{s.get('members')}，"
          f"份额日 {s.get('shares_as_of')}；成员数据停更 {s.get('data_stale')}")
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
