"""期权定价位置的读数 —— 给 `/etf-intraday` 的「波动定价」面板供数。

只回答一件事：**当前 ATM 隐含波动率处在它自己的历史什么位置，以及它相对 20 日跟踪波动
贵还是便宜。** 它不是信号，也不是建议 —— C 路回测（`--step 4`）已经证明，
在这个位置上做卖方或买方，三个结构的期望都在 ±0 附近。

口径唯一定义点在这里（API 只读产出物，不重算）：
- ATM IV：取最近到期月，按对数货币性在挂牌行权价上插值到 `K = S`，看涨看跌取平均；
- 分位：同一标的、同一算法算出的历史快照 IV 序列的经验分位（月末快照，2015-02 起）；
- RV20：标的最近 20 个交易日对数收益的标准差，年化。

产出：`data/etf_intraday/vol.json`
用法：`backend/.venv/Scripts/python.exe analysis/etf_opt_vol.py`
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _diag_industry_etf_asym as core  # noqa: E402

CHAIN = ROOT / "data/option_iv/chain.parquet"
BACKFILL = ROOT / "data/backfill_20261204/etf_daily_full.parquet"
PART_DIR = ROOT / "data/kline_etf_daily"
OUT = ROOT / "data/etf_intraday/vol.json"

V_UNITS = {
    "510050": ("510050.SH", "上证50ETF"),
    "510300": ("510300.SH", "沪深300ETF"),
    "510500": ("510500.SH", "中证500ETF"),
    "588000": ("588000.SH", "科创50ETF"),
    "588080": ("588080.SH", "科创板50ETF"),
}


def _fourth_wednesday(y: int, m: int) -> pd.Timestamp:
    d = pd.Timestamp(year=y, month=m, day=1)
    wd = (2 - d.dayofweek) % 7
    return d + pd.Timedelta(days=wd + 21)


def load_px() -> pd.DataFrame:
    """五只标的的连续价（份额折算已摊平）。backfill + 比它新的日分区。"""
    syms = [v[0] for v in V_UNITS.values()]
    base = pd.read_parquet(BACKFILL, columns=["symbol", "date", "close"])
    base["date"] = pd.to_datetime(base["date"])
    base = base[base["symbol"].isin(syms)]
    last = base["date"].max()
    extra = []
    if PART_DIR.exists():
        for p in sorted(PART_DIR.glob("date=*")):
            if p.name[5:] <= last.strftime("%Y-%m-%d"):
                continue
            f = p / "part.parquet"
            if f.exists():
                extra.append(pd.read_parquet(f, columns=["symbol", "date", "close"]))
    d = pd.concat([base] + extra, ignore_index=True) if extra else base
    d["date"] = pd.to_datetime(d["date"])
    d = d.sort_values(["symbol", "date"]).drop_duplicates(["symbol", "date"], keep="last")
    d["px"] = d.groupby("symbol", sort=False)["close"].transform(core._dejump)
    return d


def atm_table(chain: pd.DataFrame, px: pd.DataFrame) -> pd.DataFrame:
    """每个快照 × 标的的 ATM IV（同一算法，历史与当前共用）。"""
    wide = px.pivot(index="date", columns="symbol", values="px")
    rows = []
    for (dt, und), g in chain.groupby(["date", "underlying"], sort=False):
        sym = V_UNITS.get(und, (None, None))[0]
        if sym is None or dt not in wide.index:
            continue
        s0 = float(wide.at[dt, sym]) if sym in wide.columns else np.nan
        if not np.isfinite(s0) or s0 <= 0:
            continue
        cand = []
        for yymm in sorted(g["yymm"].unique()):
            ex = _fourth_wednesday(2000 + int(yymm[:2]), int(yymm[2:]))
            if ex > dt + pd.Timedelta(days=3):
                cand.append((ex, yymm))
        if not cand:
            continue
        ex, yymm = cand[0]
        sub = g[g["yymm"] == yymm]
        ivs = []
        for cp in ("C", "P"):
            s = sub[sub["cp"] == cp]
            if len(s) >= 2:
                lm = np.log(s["strike"].to_numpy(float) / s0)
                o = np.argsort(lm)
                ivs.append(float(np.interp(0.0, lm[o], s["iv"].to_numpy(float)[o])))
        if not ivs:
            continue
        rows.append({"date": dt, "underlying": und, "atm_iv": float(np.mean(ivs)),
                     "expiry": ex.strftime("%Y-%m-%d")})
    return pd.DataFrame(rows)


def month_first_dates(px: pd.DataFrame) -> set:
    """每月首个交易日 —— 分位与路径统计的固定基准。

    逐日增量一开，若把日频快照也放进分位，分位就从「按月」变成「按天加权」，
    而且新增的日频点全挤在高波期 —— 分位会随抓取量悄悄漂移（本仓最忌讳的
    「数字随重跑变成假话」）。所以**分位永远只用月度点**，当前点单独取最新交易日。
    """
    cal = pd.Series(sorted(px["date"].unique()))
    g = cal.groupby([cal.dt.year, cal.dt.month]).first()
    return set(g.to_list())


def main() -> None:
    if not CHAIN.exists():
        raise SystemExit(f"缺少期权链 {CHAIN}：先跑 analysis/_fetch_option_iv.py")
    chain = pd.read_parquet(CHAIN)
    chain["date"] = pd.to_datetime(chain["date"])
    px = load_px()
    atm = atm_table(chain, px)
    if atm.empty:
        raise SystemExit("ATM IV 表为空 —— 检查 chain 与 ETF 日历是否对齐")

    px = px.sort_values(["symbol", "date"])
    px["lret"] = np.log(px["px"]).groupby(px["symbol"], sort=False).diff()
    px["rv20"] = px.groupby("symbol", sort=False)["lret"].transform(
        lambda s: s.rolling(20, min_periods=15).std()) * np.sqrt(252)
    # 未来 20 个交易日的实现波动：用来回答「这个位置之后，波动往哪走」
    px["rv_fwd"] = px.groupby("symbol", sort=False)["rv20"].shift(-20)
    px["rv_pct"] = px.groupby("symbol", sort=False)["rv20"].transform(
        lambda s: s.rolling(500, min_periods=120).rank(pct=True))

    first_days = month_first_dates(px)

    # 高波状态的池化证据：只靠 RV 序列，不需要 IV —— 用来补「自身快照太少」的标的。
    # 与分位同一条规则：**只用月度点**，否则日频点会随抓取频率漂移这组读数（已踩）。
    hv_rows = []
    for sym2, g2 in px.groupby("symbol", sort=False):
        g2 = g2.reset_index(drop=True)
        for i in range(0, len(g2), 20):          # 非重叠
            r2 = g2.iloc[i]
            if not (np.isfinite(r2["rv20"]) and np.isfinite(r2["rv_fwd"]) and np.isfinite(r2["rv_pct"])):
                continue
            if r2["rv_pct"] < 0.85 or r2["date"] not in first_days:
                continue
            hv_rows.append({"sym": sym2, "ratio": float(r2["rv_fwd"] / r2["rv20"])})
    hv = pd.DataFrame(hv_rows)
    last_px = px.groupby("symbol").tail(1).set_index("symbol")

    as_of = atm["date"].max()
    rows = []
    for und, (sym, name) in V_UNITS.items():
        h_all = atm[atm["underlying"] == und].sort_values("date")
        if h_all.empty:
            continue
        cur = h_all[h_all["date"] == as_of]
        if cur.empty:                      # 该标的当日无快照，退回它自己最近一个月度点
            h_monthly = h_all[h_all["date"].isin(first_days)]
            if h_monthly.empty:
                continue
            cur = h_monthly.tail(1)
            as_of_und = cur["date"].iloc[0]
        else:
            as_of_und = as_of
        h = h_all[h_all["date"].isin(first_days)]
        iv = float(cur["atm_iv"].iloc[0])
        hist = h["atm_iv"].to_numpy(float)
        pct = float((hist <= iv).mean())
        r = float(last_px.at[sym, "rv20"]) if sym in last_px.index else np.nan
        ratio = iv / r if np.isfinite(r) and r > 0 else np.nan

        # —— 同位置之后的波动路径：只用该标的自己的快照，样本不足就留空，不拿全库凑数
        s = px[px["symbol"] == sym].set_index("date")
        hh = h.copy()
        hh["rv"] = hh["date"].map(s["rv20"])
        hh["rv_fwd"] = hh["date"].map(s["rv_fwd"])
        hh["ratio"] = hh["atm_iv"] / hh["rv"]
        hh = hh.dropna(subset=["ratio", "rv_fwd"])
        path = None
        if np.isfinite(ratio) and len(hh):
            pool = hh[(hh["ratio"] - ratio).abs() <= 0.10]
            if len(pool) < 4:
                pool = hh[hh["ratio"] <= ratio + 0.10]
            if len(pool) >= 4:
                # 只报无量纲量：绝对水平（之后 RV 是多少）与逐快照差（IV − 未来 RV）
                # 是两种footing，并排放会互相打架（上证50 就出现过 +121bp 却「之后 RV 24%」）。
                path = {
                    "n": int(len(pool)),
                    "fwd_ratio_med": round(float((pool["atm_iv"] / pool["rv_fwd"]).median()), 3),
                    "iv_wins": round(float((pool["rv_fwd"] < pool["atm_iv"]).mean()), 3),
                    "episodes": sorted({d.strftime("%Y-%m") for d in pool["date"]})[-5:],
                }

        proxy = None
        if path is None and len(hv):
            o = hv[hv["sym"] != sym]
            if len(o) >= 20:
                proxy = {"kind": "high_vol_pooled", "n": int(len(o)),
                         "rv_ratio_med": round(float(o["ratio"].median()), 3),
                         "fell": round(float((o["ratio"] < 1).mean()), 3)}

        rows.append({
            "underlying": sym, "name": name,
            "atm_iv": round(iv, 4),
            "iv_pct": round(pct, 3),
            "rv20": None if not np.isfinite(r) else round(r, 4),
            "ratio": round(ratio, 3) if np.isfinite(ratio) else None,
            "front_expiry": str(cur["expiry"].iloc[0]),
            "n_hist": int(len(h)),
            "path": path,
            "proxy": proxy,
        })

    # 同类高波状态下，市场给的 IV÷RV（状态匹配参照，跨标的）
    sm = atm.copy()
    sm["sym"] = sm["underlying"].map(lambda u: V_UNITS[u][0])
    sm = sm[sm["date"].isin(first_days)]
    sm = sm.join(px.set_index(["symbol", "date"])[["rv20", "rv_pct"]], on=["sym", "date"]).dropna()
    sm["ratio"] = sm["atm_iv"] / sm["rv20"]
    hi = sm[sm["rv_pct"] >= 0.85]
    state_ref = ({"n": int(len(hi)),
                  "median": round(float(hi["ratio"].median()), 3),
                  "p25": round(float(hi["ratio"].quantile(0.25)), 3),
                  "p75": round(float(hi["ratio"].quantile(0.75)), 3)} if len(hi) >= 20 else None)

    rows.sort(key=lambda x: -(x["iv_pct"] or 0))
    payload = {
        "as_of": str(as_of.date()),
        "rows": rows,
        "state_ref": state_ref,
        "hist_note": (f"分位只用「每月首个交易日」的快照（口径固定，不随逐日增量漂移）；"
                      f"各标的历史长度不同（最少 {min(r['n_hist'] for r in rows)} 点 · "
                      f"全库 {int(atm['date'].nunique())} 个抓取日）"),
        "proxy_note": ("自身快照不足时，用其它标的的高波状态样本（RV 分位≥85%、非重叠）"
                       "估「之后波动会降到几倍」；这是 RV 的路径，不含 IV 定价。"),
        "state_note": ("state_ref = 同类高波状态下市场普遍给的 IV÷RV。"
                       "高波时 IV 低于 RV 是常态，不是错价——判断便宜要看它相对这个参照的位置。"),
        "path_note": ("波动路径 = 该标的自己的快照里，IV÷RV 与本日相差 ≤0.10 的那些，"
                      "看它们之后 20 个交易日的实现波动；不足 4 个则放宽到「不高于本日」"),
        "limits": [
            "分位是「相对自己的历史」，不是跨标的可比：5 个标的各算各的。",
            "RV20 是跟踪波动，不是前瞻波动；两者在震荡切换期会背离。",
            "波动路径的 n 是「快照数」，不是独立事件数：同一个月五只标的会一起出现。",
            "这不是信号：C 路回测里三个结构（裸卖/铁鹰/买宽跨）的期望都在 ±0 附近。",
            "快照是月末 + 最新交易日，不是逐日连续序列。",
        ],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"as_of {payload['as_of']}  {len(rows)} 个标的")
    for r in rows:
        p = r["path"]
        if p:
            tail = f"  n={p['n']:>3} 之后IV/RV {p['fwd_ratio_med']:>4.2f} 胜 {p['iv_wins']*100:3.0f}%"
        elif proxy:
            tail = f"  池化 n={proxy['n']:>3} 之后RV×{proxy['rv_ratio_med']:>4.2f} 回落 {proxy['fell']*100:3.0f}%"
        else:
            tail = "  样本不足"
        print(f"  {r['name']:<12} IV {r['atm_iv']*100:5.1f}%  分位 {r['iv_pct']*100:4.0f}%  "
              f"RV20 {('%.1f%%' % (r['rv20']*100)) if r['rv20'] else '--':>6}  "
              f"IV/RV {r['ratio'] if r['ratio'] else '--':>5}{tail}")
    if state_ref:
        print(f"\n同类高波状态下市场给的 IV÷RV：中位 {state_ref['median']:.2f}"
              f"（{state_ref['p25']:.2f}~{state_ref['p75']:.2f}，n={state_ref['n']}）")
    print(f"→ {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
