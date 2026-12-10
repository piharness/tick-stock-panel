"""行业 ETF 上的「高抛低吸」：时序版 vs 截面版。

用户的策略是**时序**的——同一只 ETF 跌了买、涨了卖，赌它自己回归。
这里测的是它的**截面**版本——20 个行业之间，买跌得最惨的、卖涨得最猛的，赌行业间轮动。

两个版本共用同一批标的、同一段窗口、同一套成本口径，只换「跟谁比」：
  时序 = 跟自己的历史比（VR≈0.97，几乎没有记忆）
  截面 = 跟同期的其它行业比（A 股全期最硬的套路是 20 日反转，+205bp/月 t 4.79）

如果截面版显著强于时序版，变体的方向就不是「调参数」，是「换比较对象」。

口径：
- 池：20 个行业，每行业取当日成交额最大的一只 ETF（F6 口径），2015-01~2026-12
- 调仓：每 20 个交易日，T 日收盘排序，T+1 收盘换仓
- 分组：截面 5 组，每组约 4 个行业；多空 = 最差组 − 最好组
- 状态门控：全池 20 日波动在 500 日内的分位 > 66%（高波）才开新仓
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

OUT = ROOT / "analysis/_diag_etf_variant_result.json"
START = "2015-01-01"
HOLD = 20
N_GROUP = 5
MIN_AMT = 3.0e7
VOL_HI = 0.66


def load() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    base = pd.read_parquet(core.ETF_FILE, columns=["symbol", "date", "close", "amount"])
    base["date"] = pd.to_datetime(base["date"])
    last = base["date"].max()
    frames = [base]
    for p in sorted((ROOT / "data/kline_etf_daily").glob("date=*")):
        f = p / "part.parquet"
        if pd.Timestamp(p.name[5:]) > last and f.exists():
            x = pd.read_parquet(f, columns=["symbol", "date", "close", "amount"])
            x["date"] = pd.to_datetime(x["date"])
            frames.append(x)
    e = pd.concat(frames, ignore_index=True).drop_duplicates(["symbol", "date"], keep="last")
    inst = pd.read_parquet(core.INST_FILE)
    nm = dict(zip(inst.symbol, inst.name))
    e["name"] = e.symbol.map(nm).fillna("")
    e["ind"] = [core.classify(str(n), s) for s, n in zip(e.symbol, e.name)]
    e = e[e.ind.notna() & (e.date >= pd.Timestamp(START))].copy()
    e = e.sort_values(["symbol", "date"], kind="mergesort")
    e["close"] = e.groupby("symbol", sort=False)["close"].transform(
        lambda s: core._dejump(s.reset_index(drop=True)).set_axis(s.index) if len(s) > 1 else s
    )
    close = e.pivot(index="date", columns="symbol", values="close").sort_index()
    amt = e.pivot(index="date", columns="symbol", values="amount").sort_index()
    ind = e.drop_duplicates("symbol").set_index("symbol")["ind"]
    return close, amt, ind


def ind_nav(close: pd.DataFrame, ind: pd.Series) -> pd.DataFrame:
    """行业净值 = 同行业全部 ETF 的等权日收益累乘。

    不用「每天取成交额最大的那只」——那等于每天追当时最热的 ETF，
    而热门本身与近期涨幅正相关，会把未来收益算进信号（前视）。
    """
    ret = close.pct_change()
    cols = {}
    for k, g in ind.groupby(ind):
        syms = [s for s in g.index if s in ret.columns]
        if not syms:
            continue
        cols[k] = ret[syms].mean(axis=1, skipna=True)
    r = pd.DataFrame(cols).sort_index()
    nav = (1.0 + r.fillna(0.0)).cumprod()
    return nav.where(r.notna())


def stats(r: np.ndarray, periods_per_year: float | None = None) -> dict:
    r = r[np.isfinite(r)]
    if len(r) < 20:
        return {}
    n = len(r)
    mean = float(r.mean())
    sd = float(r.std(ddof=1))
    t = mean / (sd / np.sqrt(n)) if sd > 0 else np.nan
    cum = float(np.prod(1 + r) - 1)
    out = {
        "n": n, "mean_bp": round(mean * 1e4, 1), "t": round(float(t), 2),
        "win": round(float((r > 0).mean()) * 100, 1),
        "sd_bp": round(sd * 1e4, 1),
        "cum_pct": round(cum * 100, 2),
        "mdd_pct": round(float((np.cumprod(1 + r) / np.maximum.accumulate(np.cumprod(1 + r)) - 1).min()) * 100, 2),
    }
    if periods_per_year:
        out["ann_pct"] = round(((1 + cum) ** (periods_per_year / n) - 1) * 100, 2)
    return out


def main() -> None:
    close, amt, ind = load()
    px = ind_nav(close, ind)
    print(f"行业等权净值面板 {px.shape}，行业 {px.shape[1]} 个")
    ret = px.pct_change()
    r20 = px / px.shift(HOLD) - 1.0
    vol20 = ret.rolling(20, min_periods=15).std()
    vol_pct = vol20.mean(axis=1).rolling(500, min_periods=250).rank(pct=True)

    dates = px.index
    ppy = 250.0 / HOLD
    res: dict = {"_meta": {"window": f"{dates[0].date()}~{dates[-1].date()}",
                           "industries": int(px.shape[1]), "hold": HOLD,
                           "n_group": N_GROUP, "vol_hi": VOL_HI,
                           "nav": "同行业全部 ETF 等权日收益累乘"}}

    # ---------- 截面：每 HOLD 日调仓，多最差组 / 空最好组
    xs_all, xs_hi = [], []
    for i in range(0, len(dates) - HOLD, HOLD):
        t = dates[i]
        sig = r20.iloc[i].dropna()
        if len(sig) < N_GROUP * 2:
            continue
        fwd = px.iloc[i + HOLD] / px.iloc[i] - 1.0
        fwd = fwd.reindex(sig.index).dropna()
        sig = sig.reindex(fwd.index)
        if len(sig) < N_GROUP * 2:
            continue
        q = pd.qcut(sig.rank(method="first"), N_GROUP, labels=False)
        lo = fwd[q == 0].mean()
        hi = fwd[q == N_GROUP - 1].mean()
        spread = lo - hi
        xs_all.append(float(spread))
        v = vol_pct.iloc[i]
        if np.isfinite(v) and v > VOL_HI:
            xs_hi.append(float(spread))
    res["cross_section_all"] = stats(np.array(xs_all), ppy)
    res["cross_section_highvol"] = stats(np.array(xs_hi), ppy)

    # 只多：最差组 − 全池均值
    xs_long = []
    for i in range(0, len(dates) - HOLD, HOLD):
        t = dates[i]
        sig = r20.iloc[i].dropna()
        if len(sig) < N_GROUP * 2:
            continue
        fwd = (px.iloc[i + HOLD] / px.iloc[i] - 1.0).reindex(sig.index).dropna()
        sig = sig.reindex(fwd.index)
        if len(sig) < N_GROUP * 2:
            continue
        q = pd.qcut(sig.rank(method="first"), N_GROUP, labels=False)
        xs_long.append(float(fwd[q == 0].mean() - fwd.mean()))
    res["cross_section_long_only"] = stats(np.array(xs_long), ppy)

    # ---------- 时序：单只行业跌 5% 后买入，按「事件日」聚类（同日多行业 = 一次）
    ts_by_day: dict = {}
    ts_base_by_day: dict = {}
    for j in range(px.shape[1]):
        s_ = px.iloc[:, j]
        r1 = s_.pct_change()
        fwd = s_.shift(-HOLD) / s_ - 1.0
        ev = (r1 < -0.05) & fwd.notna()
        for t in px.index[ev]:
            ts_by_day.setdefault(t, []).append(float(fwd.loc[t]))
        for t, v in fwd.dropna().items():
            ts_base_by_day.setdefault(t, []).append(float(v))
    ts_daily = np.array([np.mean(v) for v in ts_by_day.values()])
    base_daily = np.array([np.mean(v) for v in ts_base_by_day.values()])
    res["time_series_dip5"] = stats(ts_daily)
    res["time_series_dip5"]["event_days"] = len(ts_daily)
    res["time_series_dip5"]["raw_events"] = int(sum(len(v) for v in ts_by_day.values()))
    res["time_series_all"] = stats(base_daily)
    res["time_series_all"]["event_days"] = len(base_daily)

    # 持有期扫描：同一批事件，看 5/10/20/40 日
    print("\n=== 单行业跌 5% 后，不同持有期（按事件日聚类）===")
    hold_scan = {}
    for h in (5, 10, 20, 40):
        by_day = {}
        for j in range(px.shape[1]):
            s_ = px.iloc[:, j]
            fwd = s_.shift(-h) / s_ - 1.0
            ev = (s_.pct_change() < -0.05) & fwd.notna()
            for t in px.index[ev]:
                by_day.setdefault(t, []).append(float(fwd.loc[t]))
        v = np.array([np.mean(x) for x in by_day.values()])
        base_v = []
        for j in range(px.shape[1]):
            s_ = px.iloc[:, j]
            base_v.append(s_.shift(-h) / s_ - 1.0)
        bm = pd.concat(base_v, axis=1).mean(axis=1).dropna().to_numpy()
        st_ = stats(v)
        st_["base_bp"] = round(float(bm.mean()) * 1e4, 1)
        st_["excess_bp"] = round(st_["mean_bp"] - st_["base_bp"], 1)
        hold_scan[str(h)] = st_
        print(f"  h={h:>2}  n={st_['n']:>4}  均值 {st_['mean_bp']:>7}bp  基准 {st_['base_bp']:>6}bp  "
              f"超额 {st_['excess_bp']:>7}bp  t {st_['t']:>5}  胜率 {st_['win']}%")
    res["hold_scan"] = hold_scan

    # ---------- 分年
    yr = {}
    i = 0
    while i < len(dates) - HOLD:
        t = dates[i]
        sig = r20.iloc[i].dropna()
        if len(sig) >= N_GROUP * 2:
            fwd = (px.iloc[i + HOLD] / px.iloc[i] - 1.0).reindex(sig.index).dropna()
            sig = sig.reindex(fwd.index)
            if len(sig) >= N_GROUP * 2:
                q = pd.qcut(sig.rank(method="first"), N_GROUP, labels=False)
                yr.setdefault(str(t.year), []).append(float(fwd[q == 0].mean() - fwd[q == N_GROUP - 1].mean()))
        i += HOLD
    res["by_year_xs"] = {k: round(float(np.mean(v)) * 1e4, 0) for k, v in sorted(yr.items()) if v}

    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    print("\n=== 四种做法，同一批标的 ===")
    print(f"{'做法':<28}{'n':>5}{'均值bp':>9}{'t':>6}{'胜率%':>7}{'年化%':>8}{'累计%':>8}")
    for k, label in [("cross_section_all", "截面：多最差5组−空最好"),
                     ("cross_section_highvol", "截面：同上，仅高波状态"),
                     ("cross_section_long_only", "截面：只多最差组−全池"),
                     ("time_series_dip5", "时序：单只跌5%后买20日"),
                     ("time_series_all", "时序基准：任意日买20日")]:
        s = res.get(k, {})
        if not s:
            continue
        print(f"{label:<28}{s['n']:>5}{s['mean_bp']:>9}{s['t']:>6}{s['win']:>7}"
              f"{s.get('ann_pct', 0):>8}{s['cum_pct']:>8}")

    print("\n=== 截面多空分年（bp）===")
    print("  " + "  ".join(f"{k}:{v:+.0f}" for k, v in res["by_year_xs"].items()))
    print(f"\n写出 {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()


def simulate_tp(px: pd.DataFrame, h: int = 20, tps=(0.02, 0.04, 0.06, None)) -> dict:
    """跌 5% 后买入，触及 +tp 即卖，否则持满 h 日。量化「落袋为安」的代价。"""
    c = px.to_numpy(dtype=np.float64)
    T, N = c.shape
    r1 = np.vstack([np.full((1, N), np.nan), c[1:] / c[:-1] - 1.0])
    out = {}
    for tp in tps:
        rets, days = [], []
        for j in range(N):
            for t in range(T - h - 1):
                if not (np.isfinite(r1[t, j]) and r1[t, j] < -0.05):
                    continue
                p0 = c[t, j]
                if not np.isfinite(p0):
                    continue
                path = c[t + 1: t + h + 1, j] / p0 - 1.0
                if not np.isfinite(path).all():
                    continue
                if tp is None:
                    rets.append(path[-1]); days.append(h)
                    continue
                hit = np.where(path >= tp)[0]
                if len(hit):
                    rets.append(tp); days.append(int(hit[0]) + 1)
                else:
                    rets.append(path[-1]); days.append(h)
        r = np.array(rets)
        key = "hold20" if tp is None else f"tp{int(tp*100)}"
        out[key] = {
            "n": int(len(r)),
            "mean_bp": round(float(r.mean()) * 1e4, 1),
            "median_bp": round(float(np.median(r)) * 1e4, 1),
            "win": round(float((r > 0).mean()) * 100, 1),
            "avg_days": round(float(np.mean(days)), 1),
            "sd_bp": round(float(r.std(ddof=1)) * 1e4, 1),
        }
    return out
