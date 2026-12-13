"""验证个股五态信号的历史预测力 —— 页面上那些数字配不配被信任。

## 为什么必须做

事件流的 200/100/300、谱的 5pp/3pp 分段，全部只用 2024-09 与 2026-11 两个
大底校准（n=2）。观察站越精密越会制造信任感，所以要在全历史上回答：
**这些条件触发之后，市场后来真的涨了吗？**

## 三个待验假设（全部用等权指数做收益基准——个股分布的对面就是等权）

- V1 事件流：`to_bottom_forming ≥200` 的波、按持续性规则判「成立」后
  20/60 日收益。原假设：成立组显著好于无条件基线，失败组不要求。
- V2 恐慌浓度：`bottom_forming 占比 > 50%` 之后 20/60 日收益。
- V3 跌势极值：`downtrend 占比 > 70%`（2024-02-05 是 82.7%、2026-11-20 是
  74.5%，两个肉眼可见的大底）之后 20/60 日收益。
- V4 谱的代理：「转入底部形成 ≥100 只/日」= 深色段触达 0pp 的瞬间（谱只有
  当日快照没有历史，用它当代理），看 20 日收益是否好于随机日。

样本量预期很小（可能 3–8 次），所以产出的是**方向与量级**，不是显著性。
结论写进 docs/，n 不够的地方如实说 n 不够。

## 产出

`docs/stock-state-signal-validation-20261213.md` + 控制台摘要。只读，不写 data/。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services import stock_state  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HORIZONS = (20, 60)


def load_ew_index() -> pd.Series:
    """等权指数：regime_breadth（2005 起，到 11-27）+ enriched 中位收益补 12 月。"""
    b = pl.read_parquet(ROOT / "data/regime_breadth/part.parquet", columns=["date", "ew_index"])
    b = b.to_pandas()
    b["date"] = pd.to_datetime(b["date"])
    b = b.dropna().sort_values("date").set_index("date")["ew_index"]
    q = pl.read_parquet(ROOT / "data/_tmp_2026_k.parquet", columns=["date", "change_pct"]).to_pandas()
    q["date"] = pd.to_datetime(q["date"])
    dec = q[q["date"] > pd.Timestamp("2026-11-27")].groupby("date")["change_pct"].median().sort_index()
    last = float(b.iloc[-1])
    extra = {}
    for d, r in dec.items():
        last *= (1 + r)
        extra[d] = last
    return pd.concat([b, pd.Series(extra, name="ew_index")]).sort_index()


def fwd_stats(ew: pd.Series, cond_dates: list[pd.Timestamp], label: str, whole: pd.Series) -> dict:
    out: dict = {"label": label, "n": len(cond_dates), "samples": []}
    for h in HORIZONS:
        rets = []
        for d in cond_dates:
            pos = ew.index.get_indexer([d], method="nearest")[0]
            if pos + h >= len(ew):
                continue
            rets.append(float(ew.iloc[pos + h] / ew.iloc[pos] - 1))
        if rets:
            arr = np.array(rets)
            out[f"fwd{h}"] = {
                "median": round(float(np.median(arr)), 4),
                "mean": round(float(arr.mean()), 4),
                "win": round(float((arr > 0).mean()), 3),
                "n": len(arr),
            }
        else:
            out[f"fwd{h}"] = {"median": None, "mean": None, "win": None, "n": 0}
    # 无条件基线（同窗口）
    for h in HORIZONS:
        base = (ew.shift(-h) / ew - 1).dropna()
        out[f"base{h}"] = {"median": round(float(base.median()), 4), "win": round(float((base > 0).mean()), 3)}
    return out


def main() -> None:
    hist = pl.read_parquet(ROOT / "data/stock_state_history.parquet").to_pandas()
    hist["date"] = pd.to_datetime(hist["date"])
    trans = pl.read_parquet(ROOT / "data/stock_state_transitions.parquet").to_pandas()
    trans["date"] = pd.to_datetime(trans["date"])
    hist = hist.merge(trans, on="date", how="left").fillna({"to_bottom_forming": 0, "to_downtrend": 0})
    hist["bf_share"] = hist["bottom_forming"] / hist["n"]
    hist["dn_share"] = hist["downtrend"] / hist["n"]

    ew = load_ew_index()
    ew = ew[ew.index >= hist["date"].min()]

    # V1 事件流全历史
    t_pl = pl.from_pandas(hist[["date", "to_bottom_forming", "to_downtrend"]].rename(
        columns={"to_bottom_forming": "to_bottom_forming", "to_downtrend": "to_downtrend"}
    ))
    events = stock_state._events(t_pl)
    for e in events:
        d = pd.Timestamp(e["date"])
        pos = ew.index.get_indexer([d], method="nearest")[0]
        e["fwd20"] = round(float(ew.iloc[min(pos + 20, len(ew) - 1)] / ew.iloc[pos] - 1), 4) if pos + 20 < len(ew) else None
        e["fwd60"] = round(float(ew.iloc[min(pos + 60, len(ew) - 1)] / ew.iloc[pos] - 1), 4) if pos + 60 < len(ew) else None
    ok = [e for e in events if e["verdict"] == "成立"]
    fail = [e for e in events if e["verdict"] == "失败"]
    v1 = {
        "label": "V1 事件流（≥200只放量+10日持续性）",
        "n_events": len(events),
        "n_ok": len(ok), "n_fail": len(fail),
        "events": events,
        "ok_fwd20_median": round(float(np.median([e["fwd20"] for e in ok if e["fwd20"] is not None])), 4) if ok else None,
        "ok_fwd60_median": round(float(np.median([e["fwd60"] for e in ok if e["fwd60"] is not None])), 4) if ok else None,
        "base_fwd20": round(float((ew.shift(-20) / ew - 1).median()), 4),
        "base_fwd60": round(float((ew.shift(-60) / ew - 1).median()), 4),
    }

    # V2 / V3 / V4
    cond_bf = hist[hist["bf_share"] > 0.50]
    cond_dn = hist[hist["dn_share"] > 0.70]
    trans_dates = hist[hist["to_bottom_forming"] >= 100]["date"].tolist()

    v2 = fwd_stats(ew, cond_bf["date"].tolist(), "V2 底部形成占比>50%", ew)
    v3 = fwd_stats(ew, cond_dn["date"].tolist(), "V3 下行占比>70%（跌势极值）", ew)
    v4 = fwd_stats(ew, trans_dates, "V4 谱代理：单日转入底形成≥100只", ew)

    result = {"v1": v1, "v2": v2, "v3": v3, "v4": v4, "as_of": str(hist["date"].max().date()), "window": [str(hist["date"].min().date()), str(hist["date"].max().date())]}
    print(json.dumps(result, ensure_ascii=False, indent=1, default=str))

    out = ROOT / "data" / ".scratch" / "stock_state_validation.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"saved -> {out}")


if __name__ == "__main__":
    main()
