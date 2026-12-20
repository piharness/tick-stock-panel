"""五重底工作假设：历史复核 + 2026-12-18 当前状态。

不预测点位，只回答三个问题：
1. 历史大底前后，政策/估值/情绪/技术/资金五个面分别能观测到什么？
2. 2026-12-18 收盘时，五个面各自走到了哪一步？
3. 哪些读数会推翻「政策底已现、市场底在确认」这个工作假设？

数据全部来自本地；外部事实（10Y 国债、两融余额、2026-11-27 国常会）
只在报告里引用并标注来源。输出：analysis/_five_bottoms_state_20261220.json
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = ROOT / "analysis" / "_five_bottoms_state_20261220.json"

AS_OF = "2026-12-18"
INDEX_FILES = {
    "上证": "index_history/000001.SH.parquet",
    "沪深300": "index_history/000300.SH.parquet",
    "中证500": "index_history/000905.SH.parquet",
    "中证1000": "index_history/000852.SH.parquet",
    "创业板": "index_history/399006.SZ.parquet",
    "科创50": ".scratch/analog/idx/000688.SH.parquet",
    "上证50": ".scratch/analog/idx/000016.SH.parquet",
}
SYMBOLS = {
    "上证": "000001.SH",
    "沪深300": "000300.SH",
    "中证500": "000905.SH",
    "中证1000": "000852.SH",
    "创业板": "399006.SZ",
    "科创50": "000688.SH",
    "上证50": "000016.SH",
}

# 公开政策/国家队事件（与 docs/falsify-five-bottoms-verdict-20261220.md 同口径，
# 新增 2026-11-27 国常会；后者样本未走完，单独列，不并入统计）。
EVENTS = [
    ("2008-04-24", "印花税下调 3‰→1‰"),
    ("2008-09-18", "汇金宣布增持三大行"),
    ("2011-10-10", "汇金增持四大行"),
    ("2012-10-10", "汇金增持四大行"),
    ("2013-06-20", "汇金首持ETF"),
    ("2015-07-08", "证金公司入场"),
    ("2018-10-19", "高层喊话稳市场"),
    ("2022-03-16", "金融委喊话稳预期"),
    ("2023-10-11", "汇金增持四大行+ETF"),
    ("2024-02-06", "汇金扩大ETF增持"),
    ("2024-09-24", "一揽子政策"),
    ("2025-04-07", "汇金类平准基金定位"),
]


def read_index(symbol: str) -> pd.Series:
    """全历史收盘；.scratch 只到 12-10/11，用 kline_index_daily 续到 12-18。"""
    p = DATA / "index_history" / f"{symbol}.parquet"
    if p.exists():
        df = pq.ParquetFile(p).read().to_pandas()
        df["date"] = pd.to_datetime(df["date"])
        s = df.sort_values("date").set_index("date")["close"].astype(float)
    else:
        df = pq.ParquetFile(DATA / ".scratch" / "analog" / "idx" / f"{symbol}.parquet").read().to_pandas()
        df["date"] = pd.to_datetime(df["date"])
        s = df.sort_values("date").set_index("date")["close"].astype(float)

    last = s.index.max()
    parts = sorted((DATA / "kline_index_daily").glob("date=*/part.parquet"))
    for part in parts[-10:]:
        d = pd.Timestamp(part.parent.name.split("=", 1)[1])
        if d <= last:
            continue
        x = pq.ParquetFile(part).read().to_pandas()
        row = x[x["symbol"] == symbol]
        if len(row):
            s.loc[d] = float(row["close"].iloc[0])
    return s.sort_index()


def index_snapshot(name: str, s: pd.Series) -> dict:
    y26 = s[s.index >= "2026-01-01"]
    peak_d, peak = y26.idxmax(), float(y26.max())
    after = s[s.index >= peak_d]
    low_d, low = after.idxmin(), float(after.min())
    last_d, last = s.index[-1], float(s.iloc[-1])
    row = {
        "name": name,
        "symbol": SYMBOLS[name],
        "last_date": last_d.date().isoformat(),
        "close": round(last, 2),
        "peak_date": peak_d.date().isoformat(),
        "peak": round(peak, 2),
        "low_date": low_d.date().isoformat(),
        "low": round(low, 2),
        "drawdown_pct": round((last / peak - 1) * 100, 1),
        "rebound_pct": round((last / low - 1) * 100, 1),
    }
    for n in (20, 60, 120, 250):
        ma = s.rolling(n).mean().iloc[-1]
        row[f"vs_ma{n}_pct"] = round((last / ma - 1) * 100, 1)
    return row


def load_regime() -> tuple[pd.DataFrame, dict]:
    r = pq.read_table(DATA / "regime_history" / "part.parquet").to_pandas()
    r["date"] = pd.to_datetime(r["date"])
    r = r.sort_values("date").set_index("date")
    amt20 = r["total_amount"].rolling(20).mean()

    y26 = r[r.index >= "2026-01-01"]
    since_sep = r[r.index >= "2026-09-01"]
    low_breadth_d = since_sep["above_ma20_pct"].idxmin()
    low_amt_d = y26["total_amount"].idxmin()

    up = r.loc["2025-11-01":"2026-06-30", "total_amount"].mean()
    down = r.loc["2026-07-01":"2026-11-25", "total_amount"].mean()
    post = r.loc["2026-11-26":, "total_amount"].mean()

    out = {
        "as_of": r.index[-1].date().isoformat(),
        "above_ma20_pct": round(float(r["above_ma20_pct"].iloc[-1]) * 100, 1),
        "above_ma20_low_pct": round(float(since_sep.loc[low_breadth_d, "above_ma20_pct"]) * 100, 1),
        "above_ma20_low_date": low_breadth_d.date().isoformat(),
        "limit_up_current": int(r["limit_up"].iloc[-1]),
        "limit_down_current": int(r["limit_down"].iloc[-1]),
        "limit_up_2026_max": int(y26["limit_up"].max()),
        "limit_up_2026_max_date": y26["limit_up"].idxmax().date().isoformat(),
        "total_amount_current_trillion": round(float(r["total_amount"].iloc[-1]) / 1e12, 2),
        "amount20_current_trillion": round(float(amt20.iloc[-1]) / 1e12, 2),
        "amount20_2026_peak_date": amt20.loc["2026-01-01":].idxmax().date().isoformat(),
        "amount20_2026_peak_trillion": round(float(amt20.loc["2026-01-01":].max()) / 1e12, 2),
        "amount20_current_pct_of_peak": round(float(amt20.iloc[-1] / amt20.loc["2026-01-01":].max()) * 100, 1),
        "up_leg_avg_trillion": round(float(up) / 1e12, 2),
        "down_leg_avg_trillion": round(float(down) / 1e12, 2),
        "post_low_avg_trillion": round(float(post) / 1e12, 2),
        "amount_2026_min_date": low_amt_d.date().isoformat(),
        "amount_2026_min_trillion": round(float(y26["total_amount"].min()) / 1e12, 2),
    }
    return r, out


def load_breadth_snapshot() -> dict:
    j = json.loads((DATA / "user_data" / "breadth_snapshot.json").read_text(encoding="utf-8"))
    d = j["data"]
    return {
        "as_of": j["as_of"],
        "n": d["n"],
        "median_dd250_pct": round(d["median_dd"] * 100, 1),
        "share_dd_gt_25_pct": round(d["share_below_25"] * 100, 1),
        "share_dd_10_25_pct": round(d["share_mid"] * 100, 1),
        "share_dd_lt_10_pct": round(d["share_above_10"] * 100, 1),
        "by_board": {
            k: {"n": v["n"], "median_dd250_pct": round(v["median_dd"] * 100, 1),
                "share_dd_gt_25_pct": round(v["share_below_25"] * 100, 1)}
            for k, v in d["boards"].items()
        },
    }


def load_etf_cycle() -> dict:
    anchor = pq.read_table(DATA / "research" / "national_team" / "etf_anchor_list.parquet").to_pandas()
    anchor = anchor[["symbol", "name", "cls"]]
    sh = pq.read_table(DATA / "etf_shares" / "etf_shares.parquet").to_pandas()
    sh["date"] = pd.to_datetime(sh["date"])
    px = pq.read_table(
        DATA / "etf_lifecycle" / "daily.parquet", columns=["symbol", "date", "close"]
    ).to_pandas()
    px["date"] = pd.to_datetime(px["date"])
    m = sh.merge(anchor, on="symbol", how="left").merge(px, on=["symbol", "date"], how="left")
    m["aum"] = m["shares"] * m["close"]

    dates = ["2025-11-04", "2026-01-05", "2026-01-06", "2026-06-30", "2026-09-01",
             "2026-10-09", "2026-11-03", "2026-11-25", "2026-12-11"]
    out: dict = {"as_of": m["date"].max().date().isoformat(), "series": {}}
    for dt in dates:
        row = m[m["date"] == pd.Timestamp(dt)]
        broad = row[row["cls"] == "broad"]
        eq = row[row["cls"].isin(["broad", "theme", "style"])]
        x = row[row["symbol"] == "510300.SH"]
        out["series"][dt] = {
            "broad_shares_yi": round(float(broad["shares"].sum()) / 1e8, 0),
            "broad_aum_trillion": round(float(broad["aum"].sum()) / 1e12, 3),
            "equity_etf_aum_trillion": round(float(eq["aum"].sum()) / 1e12, 3),
            "hs300_etf_510300_shares_yi": round(float(x["shares"].iloc[0]) / 1e8, 2) if len(x) else None,
            "hs300_etf_510300_aum_yi": round(float(x["aum"].iloc[0]) / 1e8, 0) if len(x) else None,
        }

    s = out["series"]
    out["broad_shares_change"] = {
        "jan_peak_to_jun_trough_pct": round((s["2026-06-30"]["broad_shares_yi"] / s["2026-01-06"]["broad_shares_yi"] - 1) * 100, 1),
        "jun_trough_to_dec11_pct": round((s["2026-12-11"]["broad_shares_yi"] / s["2026-06-30"]["broad_shares_yi"] - 1) * 100, 1),
        "dec11_vs_jan_peak_pct": round((s["2026-12-11"]["broad_shares_yi"] / s["2026-01-06"]["broad_shares_yi"] - 1) * 100, 1),
    }
    out["hs300_etf_aum"] = {
        "peak_yi": s["2026-01-06"]["hs300_etf_510300_aum_yi"],
        "jun_trough_yi": s["2026-06-30"]["hs300_etf_510300_aum_yi"],
        "dec11_yi": s["2026-12-11"]["hs300_etf_510300_aum_yi"],
        "peak_to_trough_pct": round((s["2026-06-30"]["hs300_etf_510300_aum_yi"] / s["2026-01-06"]["hs300_etf_510300_aum_yi"] - 1) * 100, 1),
        "trough_to_dec11_pct": round((s["2026-12-11"]["hs300_etf_510300_aum_yi"] / s["2026-06-30"]["hs300_etf_510300_aum_yi"] - 1) * 100, 1),
    }
    return out


def load_valuation() -> dict:
    m = pq.read_table(DATA / "financials" / "metrics" / "part.parquet").to_pandas()
    m = m[["symbol", "bps", "period_end"]].dropna(subset=["bps"])
    m = m[m["bps"] > 0]
    px = pq.ParquetFile(DATA / "kline_daily_enriched" / f"date={AS_OF}" / "part.parquet").read().to_pandas()
    px = px[["symbol", "raw_close"]]
    x = px.merge(m, on="symbol")
    x["pb"] = x["raw_close"] / x["bps"]
    x["board"] = np.select(
        [x["symbol"].str.startswith("688"), x["symbol"].str.startswith(("300", "301")),
         x["symbol"].str.startswith(("8", "4", "920"))],
        ["科创", "创业板", "北交所"], default="主板",
    )
    boards = {
        k: {"n": len(g), "pct_below_1": round(float((g["pb"] < 1).mean()) * 100, 1),
            "median_pb": round(float(g["pb"].median()), 2)}
        for k, g in x.groupby("board")
    }
    out = {
        "as_of": AS_OF,
        "method": "PB = 2026-12-18 raw_close / 2026-09-30 BPS；仅 BPS>0",
        "n": len(x),
        "pct_below_1": round(float((x["pb"] < 1).mean()) * 100, 2),
        "pct_below_08": round(float((x["pb"] < 0.8).mean()) * 100, 2),
        "median_pb": round(float(x["pb"].median()), 2),
        "by_board": boards,
        "historical_approx": [],
    }

    # 历史大底近似：用合并权益（含少数股东权益）/ 期末股本近似 BPS，
    # 系统性高估 BPS、从而高估破净率；只用于说明“不是常数”，不能当权威口径。
    bal = pq.ParquetFile(DATA / "backfill_20261117" / "fin_balance.parquet").read().to_pandas()
    bal["announce_date"] = pd.to_datetime(bal["announce_date"], errors="coerce")
    bal = bal.dropna(subset=["announce_date", "total_equity"])
    bal = bal[bal["total_equity"] > 0].sort_values(["symbol", "announce_date", "period_end"])
    sh = pq.ParquetFile(DATA / "backfill_20261117" / "fin_shares.parquet").read().to_pandas()
    sh["end_date"] = pd.to_datetime(sh["end_date"], errors="coerce")
    sh = sh.dropna(subset=["end_date", "total_shares"])
    sh = sh[sh["total_shares"] > 0].sort_values(["symbol", "end_date"])

    for dt in ["2005-06-06", "2008-10-28", "2013-06-25", "2019-01-03", "2024-02-05", AS_OF]:
        f = DATA / "kline_daily_enriched" / f"date={dt}" / "part.parquet"
        if not f.exists():
            continue
        ts = pd.Timestamp(dt)
        b = bal[bal["announce_date"] <= ts].groupby("symbol").tail(1)
        s = sh[sh["end_date"] <= ts].groupby("symbol").tail(1)
        p = pq.ParquetFile(f).read().to_pandas()[["symbol", "raw_close"]]
        y = p.merge(s[["symbol", "total_shares"]], on="symbol").merge(
            b[["symbol", "total_equity"]], on="symbol"
        )
        y["pb"] = y["raw_close"] * y["total_shares"] / y["total_equity"]
        y = y[y["pb"] > 0]
        out["historical_approx"].append({
            "date": dt,
            "n": len(y),
            "pct_below_1": round(float((y["pb"] < 1).mean()) * 100, 1),
            "median_pb": round(float(y["pb"].median()), 2),
            "aggregate_pb": round(float(y["raw_close"].mul(y["total_shares"]).sum() / y["total_equity"].sum()), 2),
        })
    return out


def event_stats(close: pd.Series, ev: str, horizon: int = 250) -> dict | None:
    pos = close.index.searchsorted(pd.Timestamp(ev))
    if pos >= len(close):
        return None
    entry_pos = pos + 1
    if entry_pos >= len(close):
        return None
    h = min(horizon, len(close) - 1 - entry_pos)
    entry = float(close.iloc[entry_pos])
    window = close.iloc[entry_pos: entry_pos + h + 1]
    return {
        "entry": round(entry, 2),
        "fwd_pct": round(float(window.iloc[-1] / entry - 1) * 100, 2),
        "mdd_pct": round(float(window.min() / entry - 1) * 100, 2),
        "days_to_trough": int(window.values.argmin()),
        "broke": bool(window.min() < entry),
        "horizon": int(h),
    }


def load_policy_events() -> dict:
    hs300 = read_index("000300.SH")
    sse = read_index("000001.SH")
    rows = []
    for ev, label in EVENTS:
        rows.append({"date": ev, "label": label,
                     "hs300": event_stats(hs300, ev), "sse": event_stats(sse, ev)})
    valid = [r for r in rows if r["hs300"] and r["hs300"]["horizon"] == 250]
    broke = [r for r in valid if r["hs300"]["broke"]]
    days = [r["hs300"]["days_to_trough"] for r in valid]
    fwd = [r["hs300"]["fwd_pct"] for r in valid]
    in_progress = {
        "date": "2026-11-27", "label": "国常会：加力发挥国家队稳市作用、优化汇金类平准基金功能",
        "hs300": event_stats(hs300, "2026-11-27", horizon=250),
        "sse": event_stats(sse, "2026-11-27", horizon=250),
    }
    return {
        "n": len(valid),
        "broke_entry": len(broke),
        "broke_entry_pct": round(100 * len(broke) / len(valid), 1),
        "days_to_trough_median": round(float(np.median(days)), 1),
        "days_to_trough_mean": round(float(np.mean(days)), 1),
        "days_to_trough_min": int(min(days)),
        "days_to_trough_max": int(max(days)),
        "days_to_trough_le_30": int(sum(d <= 30 for d in days)),
        "min_mdd_pct": round(float(min(r["hs300"]["mdd_pct"] for r in valid)), 1),
        "fwd250_positive": int(sum(x > 0 for x in fwd)),
        "fwd250_mean_pct": round(float(np.mean(fwd)), 2),
        "fwd250_median_pct": round(float(np.median(fwd)), 2),
        "events": rows,
        "in_progress": in_progress,
    }


def technical_signal(r: pd.DataFrame, sse: pd.Series) -> dict:
    shock = pd.Timestamp("2026-11-27")
    pos = sse.index.get_loc(shock)
    t3 = sse.index[pos + 3]
    shock_breadth = float(r.loc[shock, "above_ma20_pct"])
    t3_breadth = float(r.loc[t3, "above_ma20_pct"])
    avg_amt = float(r.loc[sse.index[pos + 1: pos + 4], "total_amount"].mean())
    shock_amt = float(r.loc[shock, "total_amount"])
    shock_bar = pq.ParquetFile(
        DATA / "kline_index_daily" / "date=2026-11-27" / "part.parquet"
    ).read().to_pandas()
    shock_low = float(shock_bar.loc[shock_bar["symbol"] == "000001.SH", "low"].iloc[0])
    cond = {
        "close_above_shock": bool(sse.loc[t3] > sse.loc[shock]),
        "breadth": bool(t3_breadth >= max(0.30, shock_breadth + 0.05)),
        "volume": bool(avg_amt >= 0.8 * shock_amt),
    }
    return {
        "shock_date": "2026-11-27",
        "pre_breadth_pct": round(float(r.loc[sse.index[pos - 1], "above_ma20_pct"]) * 100, 1),
        "shock_breadth_pct": round(shock_breadth * 100, 1),
        "shock_close": round(float(sse.loc[shock]), 2),
        "shock_low": round(shock_low, 2),
        "t3_date": t3.date().isoformat(),
        "t3_close": round(float(sse.loc[t3]), 2),
        "t3_breadth_pct": round(t3_breadth * 100, 1),
        "t3_avg_volume_ratio": round(avg_amt / shock_amt, 2),
        "conditions": cond,
        "confirmed": bool(all(cond.values())),
        "tier": "洗盘档" if float(r.loc[sse.index[pos - 1], "above_ma20_pct"]) < 0.15 else "修复档/趋势档",
    }


def load_margin() -> dict:
    m = pq.read_table(DATA / ".scratch" / "leverage" / "margin_snapshot.parquet").to_pandas()
    inst = pq.read_table(DATA / "instruments" / "instruments.parquet").to_pandas()[["symbol", "float_shares"]]
    px = pq.ParquetFile(DATA / "kline_daily_enriched" / f"date={AS_OF}" / "part.parquet").read().to_pandas()
    x = px[["symbol", "raw_close"]].merge(inst, on="symbol")
    float_mcap = float((x["raw_close"] * x["float_shares"]).sum())
    return {
        "snapshot_sum_trillion": round(float(m["RZRQYE"].sum()) / 1e12, 3),
        "float_mcap_trillion": round(float_mcap / 1e12, 2),
        "snapshot_ratio_pct": round(float(m["RZRQYE"].sum()) / float_mcap * 100, 2),
        "note": "本地两融快照无日期字段；报告用新华财经 2026-12-17 的 2.204 万亿做最新值",
    }


def main() -> None:
    idx = {name: read_index(SYMBOLS[name]) for name in INDEX_FILES}
    indices = [index_snapshot(name, s) for name, s in idx.items()]
    r, regime = load_regime()
    out = {
        "as_of": AS_OF,
        "indices": indices,
        "regime": regime,
        "breadth_snapshot": load_breadth_snapshot(),
        "etf_cycle": load_etf_cycle(),
        "valuation": load_valuation(),
        "policy_events": load_policy_events(),
        "technical_signal": technical_signal(r, idx["上证"]),
        "margin": load_margin(),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("written:", OUT)
    print("\nindices:")
    for x in indices:
        print(f"  {x['name']:6s} {x['close']:8.2f}  peak {x['peak_date']} {x['peak']:8.2f}  "
              f"low {x['low_date']} {x['low']:8.2f}  dd {x['drawdown_pct']:6.1f}%  "
              f"rebound {x['rebound_pct']:5.1f}%  vsMA60 {x['vs_ma60_pct']:6.1f}%")
    print("\nregime:", json.dumps(regime, ensure_ascii=False, indent=2))
    print("\nvaluation:", json.dumps({k: v for k, v in out["valuation"].items() if k != "historical_approx"},
                                      ensure_ascii=False, indent=2))
    print("historical approx:", json.dumps(out["valuation"]["historical_approx"], ensure_ascii=False, indent=2))
    print("\npolicy summary:", json.dumps({k: v for k, v in out["policy_events"].items()
                                             if k not in ("events", "in_progress")}, ensure_ascii=False, indent=2))
    print("\ntechnical:", json.dumps(out["technical_signal"], ensure_ascii=False, indent=2))
    print("\nETF:", json.dumps(out["etf_cycle"], ensure_ascii=False, indent=2))
    print("\nmargin:", json.dumps(out["margin"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
