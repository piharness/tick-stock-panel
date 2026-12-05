"""为什么「每笔 200 日更好」但「账户 20 日更好」？——把两个分母拆开。

基准是 V0（20 日、32 笔）的实际成交集合。对每一笔，按同一进场日再算
20/60/120/200 日的远期收益，得到三个量：

  1. 每笔均值：研究口径（EV/笔）—— 200 日是不是真的更好
  2. 合计/6：账户口径（sum(r)/6）—— 同样的进场集合，换成 200 日持有，账户多赚还是少赚
  3. 每槽位日：sum(r)/(n×h) —— 槽位是稀缺资源时的效率

如果 (1) 200 日更高、(2) 200 日更高，但账户实际 200 日更差，那差额只能来自
「200 日占格 → 进场集合从 32 笔缩到 7~13 笔」——即容量，不是收益。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))

import etf_watch  # noqa: E402
import _diag_industry_etf_asym as core  # noqa: E402

pd.set_option("display.width", 200, "display.max_columns", 30)
HORIZONS = (20, 60, 120, 200)

# 修复版 200 日档（skip 补丁）实际成交的 13 笔，来自
# `_diag_etf_rerun_variants.py` 同引擎 + `e["industry"] in pos: continue`。
# 不 import 补丁副本，避免把临时文件变成依赖。
V4_TAKEN = {
    ("传媒", "2021-08-18"), ("医药", "2022-02-28"), ("汽车", "2022-04-12"),
    ("电子", "2022-04-12"), ("通信", "2022-04-25"), ("公用环保", "2022-04-26"),
    ("计算机", "2022-10-13"), ("传媒", "2023-12-25"), ("电新", "2023-12-29"),
    ("计算机", "2024-01-24"), ("军工", "2024-02-01"), ("医药", "2024-02-01"),
    ("有色", "2024-02-01"),
}


def main() -> None:
    d, _ = core.load()
    d = d[["symbol", "date", "close_adj"]].dropna().sort_values(["symbol", "date"])
    by_sym = {s: g.set_index("date")["close_adj"] for s, g in d.groupby("symbol")}

    res = json.loads((ROOT / "analysis" / "_diag_etf_rerun_variants_result.json").read_text(encoding="utf-8"))
    v0 = next(r for r in res["rows"] if r["tag"].startswith("V0 "))
    t0 = v0["all_trades"]
    t4 = V4_TAKEN
    print(f"V0 成交 {len(t0)} 笔；修复版 V4 成交 13 笔，交集 {len([t for t in t0 if (t['industry'],t['entry']) in t4])}")

    rows = []
    for t in t0:
        px = by_sym.get(t["symbol"])
        if px is None:
            continue
        dates = px.index
        ent = pd.Timestamp(t["entry"])
        if ent not in dates:
            continue
        i = dates.get_loc(ent)
        rec = dict(industry=t["industry"], symbol=t["symbol"], entry=t["entry"],
                   r20_real=t["ret"], in_v4=(t["industry"], t["entry"]) in t4)
        for h in HORIZONS:
            rec[f"r{h}"] = float(px.iloc[i + h] / px.iloc[i] - 1) if i + h < len(px) else np.nan
        rows.append(rec)
    e = pd.DataFrame(rows).sort_values("entry")
    print("\n== 逐笔（同一进场日，不同持有期）==")
    show = e.copy()
    for c in ["r20_real", *[f"r{h}" for h in HORIZONS]]:
        show[c] = (show[c] * 100).round(1)
    print(show[["industry", "entry", "in_v4", "r20_real", *[f"r{h}" for h in HORIZONS]]].to_string(index=False))

    print("\n== 三个口径 ==")
    print(f"{'持有':>4} {'n':>3} {'均值':>8} {'中位':>8} {'胜率':>6} {'合计/6':>8} {'每槽位日':>9}")
    for h in HORIZONS:
        v = e[f"r{h}"].dropna()
        print(f"{h:>4} {len(v):>3} {v.mean()*1e4:>+8.0f} {v.median()*1e4:>+8.0f} "
              f"{v.gt(0).mean()*100:>5.0f}% {v.sum()/6*100:>+8.1f}% {v.sum()/(len(v)*h)*1e4:>+9.1f}bp")
    v20 = e["r20"].dropna()
    v200 = e["r200"].dropna()
    print(f"\n  同一批进场：r200 均值 {v200.mean()*1e4:+.0f} vs r20 均值 {v20.mean()*1e4:+.0f}；"
          f"200 日胜率 {v200.gt(0).mean()*100:.0f}% vs 20 日 {v20.gt(0).mean()*100:.0f}%")
    print(f"  但占格：200 日一笔 = 20 日一笔的 10 倍槽位日 → 同样 6 格，一年能开的笔数 1/10")

    print("\n== 分「V4 也买了」vs「V4 被挡掉」==")
    for flag, tag in ((True, f"V4 也买（{int(e['in_v4'].sum())} 笔）"),
                      (False, f"V4 被挡（{int((~e['in_v4']).sum())} 笔）")):
        s = e[e["in_v4"] == flag]
        print(f"  {tag}: n={len(s)}  r20 {s['r20'].mean()*1e4:+.0f}bp  r200 {s['r200'].mean()*1e4:+.0f}bp")

    # 账户实际：V4 已平仓 13 笔 vs 被挡掉的
    print("\n== 账户实际发生了什么 ==")
    took = e[e["in_v4"]]
    skipped = e[~e["in_v4"]]
    print(f"  V4 真买到的 {len(took)} 笔：200 日均值 {took['r200'].mean()*1e4:+.0f}bp，合计/6 {took['r200'].sum()/6*100:+.1f}%")
    print(f"  被挡掉的 {len(skipped)} 笔：如果按 20 日做，均值 {skipped['r20'].mean()*1e4:+.0f}bp，"
          f"合计/6 {skipped['r20'].sum()/6*100:+.1f}%；它们的 200 日均值 {skipped['r200'].mean()*1e4:+.0f}bp")
    print(f"  20 日版全 32 笔：合计/6 {e['r20'].sum()/6*100:+.1f}%；200 日同进场：合计/6 {e['r200'].sum()/6*100:+.1f}%")

    # 反弹是不是前载的
    m = e.dropna(subset=["r20", "r200"]).copy()
    m["extra"] = (1 + m["r200"]) / (1 + m["r20"]) - 1
    print("\n== 反弹的时间形状（同一批进场，n=%d）==" % len(m))
    print(f"  配对样本合计：20 日 /6 {m['r20'].sum()/6*100:+.1f}%，200 日 /6 {m['r200'].sum()/6*100:+.1f}%")
    print(f"  前 20 日：均值 {m['r20'].mean()*1e4:+.0f}bp，每天 {m['r20'].mean()/20*1e4:+.1f}bp")
    print(f"  第 20–200 日：均值 {m['extra'].mean()*1e4:+.0f}bp，每天 {m['extra'].mean()/180*1e4:+.1f}bp，"
          f"为正 {m['extra'].gt(0).mean()*100:.0f}%")
    print(f"  前段效率 {m['r20'].mean()/20 / (m['extra'].mean()/180):.1f}x")

    # 按月看：簇里有几个事件、200 日档买到几个
    m["mth"] = pd.to_datetime(m["entry"]).dt.to_period("M")
    g = m.groupby("mth").agg(events=("industry", "size"), took=("in_v4", "sum"))
    print("\n== 同月事件数 vs 200 日档实际买到数 ==")
    print(g[g["events"] >= 2].to_string())


if __name__ == "__main__":
    main()
