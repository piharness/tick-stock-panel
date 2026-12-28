"""002268（电科网安）× 大盘生命周期缩量比：看似高风险是否真的低风险。

口径
----
* 大盘 = 上证 000001.SH，ZigZag(25%) + 五态机（app.services.market_lifecycle.Lifecycle）。
* 缩量比 = 当前出清段日均量 / 上行段日均量（与页面 `vol_vs_up` / `vol_contract` 同一口径）。
* 002268 复权＝kline_daily.close × 累积 ex_factor（与 analysis/build_stock_state_history.py 同法）。
* 个股五态 = 同一台 Lifecycle，阈值 25%。
* 事件按 60 个自然日去重；前瞻收益/回撤在复权收盘上算。
* 当前日期 2026-12-28；002268 上市日 2008-08-11。

产出
----
data/.scratch/002268_volume_lifecycle.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.market_lifecycle import Lifecycle

SYMBOL = "002268.SZ"
MARKET = "000001.SH"
OUT = ROOT / "data" / ".scratch" / "002268_volume_lifecycle.json"
GAP = 60  # 交易日样本去重：事件起点相隔 >60 个自然日


def _stock() -> pd.DataFrame:
    files = sorted(str(p) for p in (ROOT / "data" / "kline_daily").glob("date=*/part*.parquet"))
    parts = []
    for f in files:
        df = pd.read_parquet(f, columns=["symbol", "date", "close", "volume"])
        d = df[df["symbol"] == SYMBOL]
        if len(d):
            parts.append(d)
    x = pd.concat(parts).drop_duplicates("date").sort_values("date").reset_index(drop=True)
    x["date"] = pd.to_datetime(x["date"])
    adj = pd.read_parquet(ROOT / "data" / "adj_factor" / "all.parquet")
    adj = adj[adj["symbol"] == SYMBOL].sort_values("trade_date")
    adj["date"] = pd.to_datetime(adj["trade_date"])
    x = x.merge(adj[["date", "ex_factor"]], on="date", how="left")
    x["ex_factor"] = x["ex_factor"].fillna(1.0)
    x["adj"] = x["close"] * x["ex_factor"].cumprod()
    x["adj"] = x["adj"] / x["adj"].iloc[0] * 100.0
    return x


def _market() -> tuple[pd.DataFrame, Lifecycle]:
    m = pd.read_parquet(ROOT / "data" / "index_history" / f"{MARKET}.parquet")
    m["date"] = pd.to_datetime(m["date"])
    m = m.sort_values("date").reset_index(drop=True)
    f = (
        pl.from_pandas(m[["date", "close", "volume"]])
        .with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10))
    )
    lc = Lifecycle(MARKET, f, 0.25, with_stats=False)
    by_date = dict(zip(lc.dates, (p.state for p in lc.points)))
    m["state"] = m["date"].dt.strftime("%Y-%m-%d").map(by_date)

    # 每一天的当前出清段缩量比：从顶到该日的累计均量 / 上行段均量。
    m["ratio_run"] = np.nan
    cycles = list(lc.cycles)
    if lc.position is not None and lc.position.cycle not in cycles:
        cycles.append(lc.position.cycle)
    for c in cycles:
        if c.dn is None:
            continue
        top = pd.Timestamp(c.high.date)
        end = pd.Timestamp(c.next_low.date) if c.next_low else m["date"].max()
        seg = m[(m["date"] >= top) & (m["date"] <= end)]
        if len(seg) == 0 or not c.up.vol:
            continue
        r = seg["volume"].cumsum() / np.arange(1, len(seg) + 1) / c.up.vol
        m.loc[seg.index, "ratio_run"] = r.values
    return m, lc


def _episodes(dates: list[pd.Timestamp]) -> list[list[pd.Timestamp]]:
    out: list[list[pd.Timestamp]] = []
    for d in dates:
        if not out or (d - out[-1][-1]).days > GAP:
            out.append([d])
        else:
            out[-1].append(d)
    return out


def _fwd(s: pd.Series, i: int, h: int) -> tuple[float | None, float | None]:
    j = i + h
    if j >= len(s):
        return None, None
    ret = float(s.iloc[j] / s.iloc[i] - 1)
    seg = s.iloc[i : j + 1]
    dd = float((seg / seg.cummax() - 1).min())
    return ret, dd


def _episode_rows(ep: list[pd.Timestamp], s: pd.Series, idx: dict[pd.Timestamp, int]) -> dict:
    i = idx.get(ep[0])
    if i is None:
        return {"start": ep[0].date().isoformat(), "end": ep[-1].date().isoformat(),
                "n_days": len(ep), "note": "002268 未上市"}
    row = {"start": ep[0].date().isoformat(), "end": ep[-1].date().isoformat(), "n_days": len(ep)}
    for h in (20, 60, 120):
        r, dd = _fwd(s, i, h)
        row[f"f{h}"] = None if r is None else round(r * 100, 1)
        row[f"dd{h}"] = None if dd is None else round(dd * 100, 1)
    return row


def _fundamentals(as_of: str, close: float) -> dict:
    inc = pd.read_parquet(ROOT / "data" / "financials" / "income" / "part.parquet")
    inc = inc[inc["symbol"] == SYMBOL].sort_values("period_end")
    bal = pd.read_parquet(ROOT / "data" / "financials" / "balance_sheet" / "part.parquet")
    bal = bal[bal["symbol"] == SYMBOL].sort_values("period_end")
    sh = pd.read_parquet(ROOT / "data" / "instruments" / "instruments.parquet")
    shares = float(sh.loc[sh["symbol"] == SYMBOL, "total_shares"].iloc[0])

    def val(df: pd.DataFrame, col: str, period: str) -> float:
        return float(df.loc[df["period_end"] == period, col].iloc[0])

    fy, q3_25, q3_26 = "2025-12-31", "2025-09-30", "2026-09-30"
    ttm_ni = val(inc, "net_income_attributable", fy) - val(inc, "net_income_attributable", q3_25) + val(inc, "net_income_attributable", q3_26)
    ttm_rev = val(inc, "revenue", fy) - val(inc, "revenue", q3_25) + val(inc, "revenue", q3_26)
    mc = shares * close
    last = bal.iloc[-1]
    return {
        "price": close,
        "total_shares": shares,
        "market_cap_yi": round(mc / 1e8, 1),
        "ttm_net_profit_yi": round(ttm_ni / 1e8, 2),
        "ttm_revenue_yi": round(ttm_rev / 1e8, 2),
        "pe_ttm": round(mc / ttm_ni, 1) if ttm_ni > 0 else None,
        "ps_ttm": round(mc / ttm_rev, 1) if ttm_rev > 0 else None,
        "q3_2026_revenue_yi": round(val(inc, "revenue", q3_26) / 1e8, 2),
        "q3_2026_net_yi": round(val(inc, "net_income_attributable", q3_26) / 1e8, 2),
        "debt_to_asset_pct": round(float(last["total_liabilities"]) / float(last["total_assets"]) * 100, 1),
        "cash_yi": round(float(last["cash_and_equivalents"]) / 1e8, 1),
        "equity_yi": round(float(last["total_equity"]) / 1e8, 1),
    }


def main() -> None:
    m, lc = _market()
    x = _stock()
    sl = Lifecycle(
        SYMBOL,
        pl.from_pandas(x[["date", "adj", "volume"]].rename(columns={"adj": "close"}))
        .with_columns(pl.col("date").cast(pl.Utf8).str.slice(0, 10)),
        0.25,
        with_stats=False,
    )
    stock_state = dict(zip(sl.dates, (p.state for p in sl.points)))
    x["stock_state"] = x["date"].dt.strftime("%Y-%m-%d").map(stock_state)
    x = x.set_index("date")
    s = x["adj"]
    idx = {d: i for i, d in enumerate(s.index)}

    cur = lc.position.cycle
    top = pd.Timestamp(cur.high.date)
    out: dict = {
        "as_of": lc.dates[-1],
        "market": {
            "cycle_no": cur.no,
            "state": lc.state.state,
            "state_label": lc.state.label,
            "top": cur.high.date,
            "drawdown": round(cur.dn.ret, 4) if cur.dn else None,
            "since_top_months": round((pd.Timestamp(lc.dates[-1]) - top).days / 30.44, 1),
            "vol_vs_up": round(cur.dn.vol / cur.up.vol, 2) if cur.dn and cur.dn.vol and cur.up.vol else None,
            "vol_contract_median": lc.profile.vol_contract_median,
        },
        "cycles": [],
        "same_stage": [],
        "episodes": {},
        "surges": [],
        "stock": {
            "first": x.index[0].date().isoformat(),
            "last": s.index[-1].date().isoformat(),
            "last_adj": round(float(s.iloc[-1]), 1),
            "total_return_x": round(float(s.iloc[-1] / s.iloc[0]), 2),
            "cagr_pct": round(((float(s.iloc[-1] / s.iloc[0])) ** (365.25 / (s.index[-1] - s.index[0]).days) - 1) * 100, 1),
            "from_2021_high_pct": round((float(s.iloc[-1] / s.max()) - 1) * 100, 1),
            "high_date": s.idxmax().date().isoformat(),
            "low_2026": s.loc["2026"].idxmin().date().isoformat(),
            "low_2026_px": round(float(s.loc["2026"].min()), 1),
            "rebound_from_2026_low_pct": round((float(s.iloc[-1] / s.loc["2026"].min()) - 1) * 100, 1),
            "from_top_to_now_pct": round((float(s.iloc[-1] / s.loc[top]) - 1) * 100, 1)
            if top in s.index else None,
            "ret20_pct": round((float(s.iloc[-1] / s.iloc[-21]) - 1) * 100, 1),
            "ret60_pct": round((float(s.iloc[-1] / s.iloc[-61]) - 1) * 100, 1),
            "state": sl.state.state,
            "state_label": sl.state.label,
        },
        "fundamentals": _fundamentals(lc.dates[-1], float(x["close"].iloc[-1])),
    }

    # 1) 完整轮回：按最终缩量比匹配当前 1.05（±0.15），并列出 002268 数据可得性。
    for c in lc.cycles:
        top_d = pd.Timestamp(c.high.date)
        bot_d = pd.Timestamp(c.next_low.date)
        if abs((c.vol_contract or 0) - 1.05) <= 0.15:
            row = {
                "no": c.no, "top": c.high.date, "bottom": c.next_low.date,
                "vol_contract": c.vol_contract, "dn_ret_pct": round(c.dn_ret * 100, 1),
                "full_bull": c.full_bull,
            }
            if top_d in s.index and bot_d in s.index:
                seg = s.loc[top_d:bot_d]
                row["stock_top_to_bottom_pct"] = round((s.loc[bot_d] / s.loc[top_d] - 1) * 100, 1)
                row["stock_max_dd_pct"] = round((seg / seg.cummax() - 1).min() * 100, 1)
            elif x.index[0] <= bot_d and top_d < x.index[0]:
                seg = s.loc[x.index[0]:bot_d]
                row["stock_from_listing_to_bottom_pct"] = round((s.loc[bot_d] / s.iloc[0] - 1) * 100, 1)
                row["stock_max_dd_pct"] = round((seg / seg.cummax() - 1).min() * 100, 1)
            else:
                row["note"] = "002268 未上市"
            out["cycles"].append(row)

    # 2) 顶后 7.5 个月：同一时点的运行缩量比（当前 1.05）。
    for c in lc.cycles:
        if c.dn is None:
            continue
        t0 = pd.Timestamp(c.high.date)
        t = t0 + pd.DateOffset(months=7, days=15)
        seg = m[(m["date"] >= t0) & (m["date"] <= t)]
        if len(seg) == 0:
            continue
        ratio = float(seg["volume"].mean() / c.up.vol) if c.up.vol else None
        row = {
            "no": c.no, "top": c.high.date, "t_plus": t.date().isoformat(),
            "ratio_run": None if ratio is None else round(ratio, 2),
            "final_ratio": c.vol_contract,
            "mkt_dn_at_t_pct": round((float(m.loc[m["date"] <= t, "close"].iloc[-1]) / c.high.price - 1) * 100, 1),
            "mkt_dn_final_pct": round(c.dn_ret * 100, 1),
        }
        t_stock = s.index[s.index <= t].max() if (s.index <= t).any() else None
        top_stock = s.index[s.index >= t0].min() if (s.index >= t0).any() else None
        if x.index[0] > t0:
            row["note"] = "002268 未上市" if x.index[0] > t else "002268 顶后上市，缺顶后前段"
        elif top_stock is not None and t_stock is not None and t_stock >= top_stock:
            row["stock_top_asof"] = top_stock.date().isoformat()
            row["stock_asof"] = t_stock.date().isoformat()
            row["stock_top_to_t_pct"] = round((s.loc[t_stock] / s.loc[top_stock] - 1) * 100, 1)
            r, dd = _fwd(s, idx[t_stock], 60)
            row["stock_fwd60_from_t_pct"] = None if r is None else round(r * 100, 1)
            row["stock_dd60_from_t_pct"] = None if dd is None else round(dd * 100, 1)
            if c.next_low and t_stock < pd.Timestamp(c.next_low.date):
                row["stock_t_to_bottom_pct"] = round(
                    (float(s.loc[pd.Timestamp(c.next_low.date)]) / s.loc[t_stock] - 1) * 100, 1
                )
        else:
            row["note"] = "002268 顶日停牌，缺当日价"
        out["same_stage"].append(row)

    # 3) 事件检验：大盘顶部形成 + 缩量比条件 + 个股自身状态。
    d = m.merge(x[["stock_state"]], left_on="date", right_index=True, how="left")
    conditions = {
        "mkt_top_ratio_1_1.1": (d["state"] == "top_forming") & d["ratio_run"].between(1.0, 1.1),
        "mkt_top_ratio_ge1_stock_up": (d["state"] == "top_forming") & (d["ratio_run"] >= 1.0) & (d["stock_state"] == "uptrend"),
        "mkt_top_ratio_ge1_stock_bottom": (d["state"] == "top_forming") & (d["ratio_run"] >= 1.0)
        & d["stock_state"].isin(["bottom_forming", "downtrend"]),
        "mkt_top_ratio_1_1.1_stock_bottom": (d["state"] == "top_forming") & d["ratio_run"].between(1.0, 1.1)
        & d["stock_state"].isin(["bottom_forming", "downtrend"]),
    }
    for name, mask in conditions.items():
        eps = _episodes(d.loc[mask, "date"].tolist())
        out["episodes"][name] = {
            "n_days": int(mask.sum()),
            "episodes": [_episode_rows(ep, s, idx) for ep in eps],
        }

    # 4) 002268 自己 60 日翻倍之后的 250 日：历史上一次都没低调过。
    x["r60"] = x["adj"] / x["adj"].shift(60) - 1
    ev = []
    last = None
    for dt, row in x.iterrows():
        if row["r60"] > 1.0 and (last is None or (dt - last).days > 120):
            ev.append(dt)
            last = dt
    for dt in ev:
        i = idx[dt]
        r, dd = _fwd(s, i, 250)
        out["surges"].append({
            "date": dt.date().isoformat(),
            "raw_close": round(float(x.loc[dt, "close"]), 2),
            "fwd20_pct": None if _fwd(s, i, 20)[0] is None else round(_fwd(s, i, 20)[0] * 100, 1),
            "fwd60_pct": None if _fwd(s, i, 60)[0] is None else round(_fwd(s, i, 60)[0] * 100, 1),
            "fwd250_pct": None if r is None else round(r * 100, 1),
            "dd250_pct": None if dd is None else round(dd * 100, 1),
        })

    # 5) 2022 年同位置的回摆（第 11 轮里的空头反弹）。
    if pd.Timestamp("2022-04-26") in s.index:
        i = idx[pd.Timestamp("2022-04-26")]
        r60, _ = _fwd(s, i, 60)
        r120, dd120 = _fwd(s, i, 120)
        seg = s.loc["2022-04-26":"2022-09-30"]
        peak = float(seg.max())
        out["2022_rebound"] = {
            "low": "2022-04-26", "peak": "2022-07-11",
            "low_to_peak_pct": round((peak / float(s.loc["2022-04-26"]) - 1) * 100, 1),
            "peak_to_2022_10_10_pct": round((float(s.loc["2022-10-10"]) / peak - 1) * 100, 1),
            "fwd60_pct": None if r60 is None else round(r60 * 100, 1),
            "fwd120_pct": None if r120 is None else round(r120 * 100, 1),
            "dd120_pct": None if dd120 is None else round(dd120 * 100, 1),
        }

    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
