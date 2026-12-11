"""T 收割的价值边界：它是 β 减震器，还是死路？（对 2026-12-11 判死的复核）

背景：2026-12-11 曾据「出清率→0 / 档间距无解 / 缩量」判 T 收割 死路并停止执行。
用户质疑：判死所用的数字本身可能带 bug，且把 ETF 做市整条线关掉是逃避。
本脚本用**直接测量**替代推理，回答两件事：

  1) 出清率到底崩没崩？（20 日内能否 +1.5% 出清）
  2) 每笔真实期望是多少？它随参数、入场条件、市场状态怎么变？
  3) 最关键：与「直接买入持有同一个 ETF」比，它到底更好还是更差？

口径（写死，改动即不可比）：
  - 买入价 = 当日收盘；出清 = 其后 20 个交易日内某日 high ≥ 买价×tgt。
  - 未出清 = 第 20 日收盘 mark-to-market（等价于时间止损）。
  - 成本：双边 0.01%（ETF 无印花税），每笔扣 0.01%。未计滑点。
  - 出清用 high 判定 ⇒ **偏乐观**（memory 已记：日线 high 成交偏乐观）。
  - 「跌 N% 后买」用当日 close/prev_close 判定，是**当日收盘后可知**的信息，无前视。
  - 分段：P1 = 2025-11-04~2026-05-31（震荡上行）、P2 = 2026-06-01~2026-12-10（下跌高波）。

已知局限：
  - 这是「每天都买」的全样本口径（含高位买入），比 T 收割 的实际入场更宽 ⇒ 期望被低估。
  - 单笔口径，不含档位预算与资金约束；与账户层结论（H2 六载体）不可直接相加。
  - 样本仅 13 个月，两个 regime，不可外推。

输出：data/.scratch/t_harvest_regime.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "t_harvest_regime.json"
SYMBOLS = ("510300.SH", "510500.SH", "512400.SH", "515220.SH", "588000.SH", "159915.SZ")
H = 20
COST = 0.0001


def load() -> pd.DataFrame:
    con = duckdb.connect()
    e = "read_parquet('data/kline_etf_enriched/date=*/part.parquet', union_by_name=true)"
    i = "read_parquet('data/kline_index_enriched/date=*/part.parquet', union_by_name=true)"
    df = con.execute(
        f"select symbol,date,high,low,close from {e} where symbol in {SYMBOLS} order by symbol,date"
    ).df()
    ix = con.execute(f"select date,close from {i} where symbol='000300.SH' order by date").df()
    for d in (df, ix):
        d["date"] = pd.to_datetime(d["date"])
    ix["ma20"] = ix["close"].rolling(20).mean()
    ix["ma60"] = ix["close"].rolling(60).mean()
    ix = ix.rename(columns={"close": "ixc"})
    return df.merge(ix, on="date", how="left")


def sim(g: pd.DataFrame, tgt: float, drop: float | None, need: str | None) -> np.ndarray:
    """单标的单笔序列。drop=当日跌幅门槛；need=额外状态条件（表达式）。"""
    h, cl = g["high"].values, g["close"].values
    d = g["close"].pct_change().values
    ok = g.eval(need).fillna(False).values if need else np.ones(len(g), bool)
    n, out = len(g), []
    for i in range(1, n - H - 1):
        if not ok[i]:
            continue
        if drop and not (d[i] <= -drop):
            continue
        b = cl[i]
        hit = None
        for j in range(i + 1, i + H + 1):
            if h[j] >= b * tgt:
                hit = j - i
                break
        out.append(tgt - 1 - COST if hit else cl[i + H] / b - 1 - COST)
    return np.array(out)


def agg(df: pd.DataFrame, tgt: float, drop: float | None = None, need: str | None = None) -> dict:
    rs = [sim(g.reset_index(drop=True), tgt, drop, need) for _, g in df.groupby("symbol")]
    r = np.concatenate([x for x in rs if len(x)]) if any(len(x) for x in rs) else np.array([])
    if not len(r):
        return {"n": 0}
    cleared = r > 0.001
    return {
        "n": int(len(r)),
        "clear_rate": round(100 * float(cleared.mean()), 1),
        "ev_pct": round(100 * float(r.mean()), 3),
        "win_rate": round(100 * float((r > 0).mean()), 1),
        "tail_pct": round(100 * float(r[~cleared].mean()), 2) if (~cleared).any() else None,
        "worst_pct": round(100 * float(r.min()), 1),
    }


def main() -> None:
    df = load()
    windows = {
        "P1_2025-11_2026-05": ("2025-11-04", "2026-05-31"),
        "P2_2026-06_2026-12": ("2026-06-01", "2026-12-10"),
    }
    res: dict = {"windows": {}, "buy_hold": {}, "note": "EV 为单笔、扣 0.01% 成本、未计滑点；出清判 high ⇒ 偏乐观"}

    for tag, (a, b) in windows.items():
        sub = df[(df.date >= a) & (df.date <= b)]
        res["windows"][tag] = {
            "spread_sweep": {f"{t*100-100:.1f}%": agg(sub, t) for t in (1.012, 1.015, 1.02, 1.03)},
            "drop_entry": {f"drop{k*100:.1f}%": agg(sub, 1.015, drop=k)
                           for k in (0.005, 0.01, 0.015, 0.02, 0.03)},
            "state_filter": {k: agg(sub, 1.015, need=v) for k, v in
                             {"MA20上": "ixc>ma20", "MA60上": "ixc>ma60"}.items()},
            "combo_drop1_5_ma20": agg(sub, 1.015, drop=0.015, need="ixc>ma20"),
        }
        # 买入持有对照（同期、同标的、期初买期末卖）
        bh = {}
        for s in SYMBOLS:
            g = sub[sub.symbol == s].sort_values("date")
            if len(g) > 1:
                bh[s] = round(100 * float(g.close.iloc[-1] / g.close.iloc[0] - 1), 2)
        res["buy_hold"][tag] = {"per_symbol": bh, "mean_pct": round(float(np.mean(list(bh.values()))), 2)}

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    for tag, w in res["windows"].items():
        print(f"=== {tag} ===")
        for k, v in w.items():
            print(f"  {k}: {v}")
        print(f"  买入持有均值: {res['buy_hold'][tag]['mean_pct']}%  {res['buy_hold'][tag]['per_symbol']}")
    print(f"-> {OUT}")


if __name__ == "__main__":
    sys.exit(main())
