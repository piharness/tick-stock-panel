"""行业 ETF vs 个股：10 日滚动收益的极值形态对照。

问题：把「极端情况」摘掉之后，行业 ETF 的 10 日最大涨幅 / 最大跌幅，
相对于个股是什么形状？分几层摘：

  样本层  —— 剔除次新股（上市前 60 个交易日）、日均额 < 3000 万、单日 |ret| > 50% 的数据错误
  分布层  —— 用 p99 / p1 代替 min / max（每个标的自成基准，不受观测数影响）
  时间层  —— 剔除全市场 10 日极端窗口（HS300 的 r10 落在 [0.5%, 99.5%] 之外）

个股按涨跌幅制度分组（主板 10% / 双创 20% / 北交所 30%），因为「个股」不是一个同质对象：
把北交所新股 +495% 和主板银行放在同一个中位数里，结论会被制度差异而不是载体差异主导。

已知偏差：
  - 个股池只含现存标的 ⇒ 低估个股左尾，本对照对 ETF 有利。
  - ETF 不做分红复权（与 `_diag_industry_etf_asym` 同口径）⇒ 单日 -1~-3% 的假跌，
    对 10 日跌幅是万分之几的噪声，不改变排序。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _diag_industry_etf_asym as core  # noqa: E402

OUT = ROOT / "analysis/_diag_etf10_extremes_result.json"
START = "2015-01-01"
MIN_AMT = 3.0e7       # 日均成交额门槛：低于此买不进，极值不可交易
MIN_OBS = 500         # 每个标的至少这么多有效 r10 观测（ETF 放宽到 250）
SEQ_SKIP = 60         # 上市前 60 个交易日不计：次新炒作不是一个可重复的形态
BAD_RET = 0.50        # 单日 |ret| > 50% ⇒ 除权/数据错误
WIN = 10
CUT_HI, CUT_LO = 0.995, 0.005

RET_COLS = {"max10", "min10", "p99", "p1", "p95", "p05", "sd", "net10"}


# ---------------------------------------------------------------- 数据
def load_stocks() -> pd.DataFrame:
    con = duckdb.connect()
    q = f"""
    SELECT symbol, date, change_pct, amount
    FROM read_parquet('{ROOT.as_posix()}/data/kline_daily_enriched/date=*/part.parquet')
    WHERE date >= '{START}'
    """
    d = con.execute(q).df()
    d["date"] = pd.to_datetime(d["date"])
    d = d.sort_values(["symbol", "date"], kind="mergesort")
    d["seq"] = d.groupby("symbol", sort=False).cumcount()
    d.loc[(d["seq"] < SEQ_SKIP) | (d["change_pct"].abs() > BAD_RET), "change_pct"] = np.nan
    return d


def load_etf() -> pd.DataFrame:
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
    e["change_pct"] = e.groupby("symbol", sort=False)["close"].pct_change()
    e["seq"] = e.groupby("symbol", sort=False).cumcount()
    e.loc[(e["seq"] < SEQ_SKIP) | (e["change_pct"].abs() > BAD_RET), "change_pct"] = np.nan
    return e


def board_of(sym: str) -> str:
    c = sym.split(".")[0]
    if sym.endswith(".BJ") or c.startswith("920"):
        return "北交所"
    if c.startswith(("300", "301", "688", "689")):
        return "双创"
    return "主板"


def to_r10(d: pd.DataFrame) -> pd.DataFrame:
    ret = d.pivot(index="date", columns="symbol", values="change_pct").sort_index()
    nav = (1.0 + ret.fillna(0.0)).cumprod()   # 停牌净值冻结
    r10 = nav / nav.shift(WIN) - 1.0
    real = ret.notna()
    r10 = r10.where(real & real.shift(WIN).fillna(False))
    amt = d.pivot(index="date", columns="symbol", values="amount").sort_index()
    amt20 = amt.rolling(20, min_periods=10).mean()
    return r10.where(amt20 >= MIN_AMT)


# ---------------------------------------------------------------- 统计
def per_symbol(r10: pd.DataFrame, min_obs: int) -> pd.DataFrame:
    v = r10.to_numpy(dtype=np.float64)
    n = np.isfinite(v).sum(0)
    rows = []
    for j in np.where(n >= min_obs)[0]:
        a = v[:, j]
        a = a[np.isfinite(a)]
        mx, mn = float(a.max()), float(a.min())
        p99, p1 = float(np.percentile(a, 99)), float(np.percentile(a, 1))
        s = pd.Series(a)
        rows.append({
            "symbol": r10.columns[j], "n": int(len(a)),
            "max10": mx, "min10": mn, "p99": p99, "p1": p1,
            "p95": float(np.percentile(a, 95)), "p05": float(np.percentile(a, 5)),
            "sd": float(a.std(ddof=1)),
            "net10": mx + mn,
            "skew": float(s.skew()), "kurt": float(s.kurt()),
            "updn_raw": mx / abs(mn) if mn < 0 else np.nan,
            "updn_tail": abs(p99 / p1) if p1 < 0 else np.nan,
            "argmax": r10.index[int(np.nanargmax(v[:, j]))],
            "argmin": r10.index[int(np.nanargmin(v[:, j]))],
        })
    return pd.DataFrame(rows)


def panel_stats(r10: pd.DataFrame, mask: np.ndarray | None = None) -> dict:
    v = r10.to_numpy(dtype=np.float64)
    if mask is not None:
        m = np.asarray(mask)
        if m.ndim == 2:
            m = m[:, 0]
        v = v[m]
    a = v[np.isfinite(v)]
    if len(a) < 1000:
        return {}
    p1, p99 = float(np.percentile(a, 1)), float(np.percentile(a, 99))
    return {
        "n": int(len(a)),
        "mean_bp": round(float(a.mean()) * 1e4, 1),
        "sd_bp": round(float(a.std(ddof=1)) * 1e4, 1),
        "p1_bp": round(p1 * 1e4, 1), "p5_bp": round(float(np.percentile(a, 5)) * 1e4, 1),
        "p50_bp": round(float(np.percentile(a, 50)) * 1e4, 1),
        "p95_bp": round(float(np.percentile(a, 95)) * 1e4, 1), "p99_bp": round(p99 * 1e4, 1),
        "min_bp": round(float(a.min()) * 1e4, 1), "max_bp": round(float(a.max()) * 1e4, 1),
        "skew": round(float(pd.Series(a).skew()), 2),
        "kurt": round(float(pd.Series(a).kurt()), 1),
        "updn_p99_p1": round(abs(p99 / p1), 2) if p1 < 0 else None,
        "pct_gt30": round(float((a > 0.30).mean()) * 1e4, 1),
        "pct_lt30": round(float((a < -0.30).mean()) * 1e4, 1),
        "freq": {f"{t:+d}%": round(float((a > t / 100).mean()) * 1e4, 1) for t in (10, 15, 20, 25, 30)},
        "freq_dn": {f"{t:+d}%": round(float((a < -t / 100).mean()) * 1e4, 1) for t in (10, 15, 20, 25, 30)},
    }


def synopsis(df: pd.DataFrame, cols: list[str]) -> dict:
    out = {}
    for c in cols:
        s = df[c].dropna()
        if not len(s):
            continue
        k = 100.0 if c in RET_COLS else 1.0
        out[c] = {
            "n": int(len(s)),
            "p10": round(float(s.quantile(0.10)) * k, 3),
            "p25": round(float(s.quantile(0.25)) * k, 3),
            "med": round(float(s.median()) * k, 3),
            "p75": round(float(s.quantile(0.75)) * k, 3),
            "p90": round(float(s.quantile(0.90)) * k, 3),
            "mean": round(float(s.mean()) * k, 3),
        }
    return out


def concentration(dates: pd.Series, top: int = 5) -> dict:
    c = dates.value_counts()
    n = int(c.sum())
    return {
        "n": n, "distinct_days": int(c.size),
        "top1": str(c.index[0].date()) if n else None,
        "top1_share": round(float(c.iloc[0] / n) * 100, 1) if n else None,
        "top5_share": round(float(c.head(top).sum() / n) * 100, 1) if n else None,
    }


# ---------------------------------------------------------------- 主流程
def main() -> None:
    print("加载个股…")
    st = load_stocks()
    st_r10 = to_r10(st)
    print(f"  {len(st):,} 行 {st.symbol.nunique()} 只 → 面板 {st_r10.shape}")
    print("加载 ETF…")
    et = load_etf()
    et_r10 = to_r10(et)
    print(f"  {len(et):,} 行 {et.symbol.nunique()} 只 {et.ind.nunique()} 行业 → 面板 {et_r10.shape}")

    ss = per_symbol(st_r10, MIN_OBS)
    ss["board"] = ss.symbol.map(board_of)
    es = per_symbol(et_r10, 250)
    es["ind"] = es.symbol.map(dict(zip(et.symbol, et.ind)))
    print(f"  per-symbol: 个股 {len(ss)}（{ss.board.value_counts().to_dict()}）, ETF {len(es)}")

    # ---------- 时间层：剔除全市场极端窗口
    hs = pd.read_parquet(core.IDX_FILE, columns=["symbol", "date", "close"])
    hs = hs[hs.symbol == "000300.SH"].copy()
    hs["date"] = pd.to_datetime(hs["date"])
    hs = hs.sort_values("date").set_index("date")["close"]
    hs_r10 = (hs / hs.shift(WIN) - 1.0).loc[lambda s: s.index >= pd.Timestamp(START)]
    hi, lo = float(hs_r10.quantile(CUT_HI)), float(hs_r10.quantile(CUT_LO))
    pos = {d: i for i, d in enumerate(st_r10.index)}
    excl = np.zeros(len(st_r10), dtype=bool)
    for d in hs_r10.index[(hs_r10 > hi) | (hs_r10 < lo)]:
        i = pos[d]
        excl[max(0, i - WIN): i + 1] = True

    exm = pd.Series(~excl, index=st_r10.index)

    def drop_rows(df: pd.DataFrame, keep: pd.Series) -> pd.DataFrame:
        a = df.to_numpy(dtype=np.float64).copy()
        a[~keep.reindex(df.index).fillna(False).to_numpy()] = np.nan
        return pd.DataFrame(a, index=df.index, columns=df.columns)

    ss_ex = per_symbol(drop_rows(st_r10, exm), MIN_OBS)
    ss_ex["board"] = ss_ex.symbol.map(board_of)
    es_ex = per_symbol(drop_rows(et_r10, exm), 200)

    # ---------- ETF 行业层去重：同行业多只 ETF 在同一日见极值，不能算独立样本
    ind_argmax = es.sort_values("max10").drop_duplicates("ind", keep="last").set_index("ind").argmax
    ind_argmin = es.sort_values("min10").drop_duplicates("ind", keep="first").set_index("ind").argmin

    cols = ["max10", "min10", "p99", "p1", "p95", "p05", "sd", "net10",
            "updn_raw", "updn_tail", "skew", "kurt"]

    res = {
        "_meta": {
            "window": f"{START} ~ {st_r10.index.max().date()}",
            "n_days": int(len(st_r10)),
            "stock_symbols_used": int(len(ss)),
            "etf_symbols_used": int(len(es)),
            "etf_industries": int(es.ind.nunique()),
            "min_amt": MIN_AMT, "min_obs": MIN_OBS, "seq_skip": SEQ_SKIP,
            "excluded_market_days": int(excl.sum()),
            "hs300_r10_p995_pct": round(hi * 100, 2),
            "hs300_r10_p005_pct": round(lo * 100, 2),
        },
        "panel": {
            "etf": panel_stats(et_r10), "stock": panel_stats(st_r10),
            "etf_exmkt": panel_stats(et_r10, exm.reindex(et_r10.index).fillna(False).to_numpy()[:, None]),
            "stock_exmkt": panel_stats(st_r10, exm.to_numpy()[:, None]),
        },
        "per_symbol": {
            "etf": synopsis(es, cols),
            "stock": synopsis(ss, cols),
            "etf_exmkt": synopsis(es_ex, cols),
            "stock_exmkt": synopsis(ss_ex, cols),
        },
        "per_symbol_by_board": {
            b: synopsis(g, cols) for b, g in ss.groupby("board")
        },
        "synchro": {
            "etf_max10_industry": concentration(ind_argmax),
            "etf_min10_industry": concentration(ind_argmin),
            "stock_max10": concentration(ss.argmax),
            "stock_min10": concentration(ss.argmin),
        },
        "by_industry": sorted(
            [{"ind": ind, "n_etf": int(len(g)),
              "max10_med": round(float(g.max10.median()) * 100, 2),
              "min10_med": round(float(g.min10.median()) * 100, 2),
              "p99_med": round(float(g.p99.median()) * 100, 2),
              "p1_med": round(float(g.p1.median()) * 100, 2),
              "sd_med_bp": round(float(g.sd.median()) * 1e4, 0)}
             for ind, g in es.groupby("ind")],
            key=lambda r: -r["sd_med_bp"],
        ),
    }
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    # ---------- 打印
    print("\n=== 面板 r10 分布 ===")
    for k, p in res["panel"].items():
        print(f"{k:<16} n={p['n']:>10,} sd={p['sd_bp']:>6.0f}bp  p1={p['p1_bp']:>8.0f}  "
              f"p99={p['p99_bp']:>7.0f}  skew={p['skew']:>5.2f} kurt={p['kurt']:>5.1f}")
        print(f"{'':<16} >+30%={p['pct_gt30']:>5.1f}bp  <-30%={p['pct_lt30']:>5.1f}bp  "
              f"min={p['min_bp']:>8.0f}  max={p['max_bp']:>7.0f}")

    def table(title: str, a: dict, b: dict, keys: list[str]) -> None:
        print(f"\n=== {title} ===")
        print(f"{'指标':<10}{'ETF':>9}{'个股':>9}{'比值':>8}")
        for c in keys:
            if c not in a or c not in b:
                continue
            am, bm = a[c]["med"], b[c]["med"]
            r = am / bm if bm else float("nan")
            print(f"{c:<10}{am:>9.2f}{bm:>9.2f}{r:>8.2f}")

    keys = ["max10", "min10", "p99", "p1", "p95", "p05", "sd", "net10",
            "updn_raw", "updn_tail", "skew", "kurt"]
    table("每个标的的 10 日极值（中位标的 / 全样本）",
          res["per_symbol"]["etf"], res["per_symbol"]["stock"], keys)
    table("同上，剔除市场极端窗口",
          res["per_symbol"]["etf_exmkt"], res["per_symbol"]["stock_exmkt"], keys)

    print("\n=== 个股分板块（中位标的 / 全样本，%）===")
    print(f"{'板块':<8}{'max10':>9}{'min10':>9}{'p99':>8}{'p1':>8}{'sd':>8}{'updn':>7}")
    for b, s in res["per_symbol_by_board"].items():
        print(f"{b:<8}{s['max10']['med']:>9.2f}{s['min10']['med']:>9.2f}"
              f"{s['p99']['med']:>8.2f}{s['p1']['med']:>8.2f}"
              f"{s['sd']['med']:>8.2f}{s['updn_raw']['med']:>7.2f}")

    print("\n=== 极值日期集中度（ETF 按行业去重）===")
    for k, v in res["synchro"].items():
        print(f"{k:<22} n={v['n']:>4}  日期={v['distinct_days']:>5}  "
              f"top1={v['top1']}({v['top1_share']}%)  top5={v['top5_share']}%")

    print("\n=== 10 日涨跌幅超过阈值的观测频率（bp，万分之）===")
    for k in ["etf", "stock", "etf_exmkt", "stock_exmkt"]:
        p = res["panel"][k]
        up = "  ".join(f"{t:>6}:{v:>6.1f}" for t, v in p["freq"].items())
        dn = "  ".join(f"{t:>6}:{v:>6.1f}" for t, v in p["freq_dn"].items())
        print(f"{k:<13} 涨 {up}\n{'':<13} 跌 {dn}")

    print("\n=== ETF 行业极值日期 top8 ===")
    for tag, s in [("max10", ind_argmax), ("min10", ind_argmin)]:
        print(f"  {tag}: " + ", ".join(f"{d.date()}" for d in s.value_counts().head(8).index))
        print(f"         " + ", ".join(f"{n}" for n in s.value_counts().head(8).values))

    print(f"\n写出 {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
