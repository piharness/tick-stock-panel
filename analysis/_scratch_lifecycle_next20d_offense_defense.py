"""生命周期轮次分批：当前往后 20 个交易日，进攻 / 防守各指数的条件分布。

口径
----
* 时钟：上证 ZigZag(25%) 的轮回（`market_lifecycle.Lifecycle.cycles`），一个轮回一个样本。
* 进攻：中证500 / 中证1000 / 创业板指；防守：中证红利（全收益 H00922）/ 上证50 / 中证消费。
* 三种切法，各自声明采样单位：
  1) `phase_aligned`：每个轮次「顶后第 N 个交易日」（N = 当前顶后交易日数），之后 20 日；
  2) `segment`：每个轮次内「顶后 100~180 日 且 回撤 −20%~−10% 且 上证=顶部形成」的那些天，
     取该轮均值，一轮一票；
  3) `cross_state`：历史上「上证=顶部形成 且 中证500=底部形成」的交易日，60 日去重后按轮次取均值。
* 每个格子都给 n（轮次数）与逐轮明细；没有 n 的比例不写。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.market_lifecycle import Lifecycle  # noqa: E402

IDX = ROOT / "data" / ".scratch" / "analog" / "idx"
OUT = ROOT / "data" / ".scratch" / "lifecycle_next20d"
OUT.mkdir(parents=True, exist_ok=True)

OFFENSE = {"000905.SH": "中证500", "000852.SH": "中证1000", "399006.SZ": "创业板指"}
DEFENSE = {"H00922": "中证红利TR", "000016.SH": "上证50", "000932.SH": "中证消费"}
ALL = {**OFFENSE, **DEFENSE}


def load_idx(sym: str) -> pl.DataFrame:
    p = IDX / f"{sym}.parquet"
    df = pd.read_parquet(p)
    df = df.rename(columns={"日期": "date", "收盘": "close", "成交量": "volume"})
    df["date"] = pd.to_datetime(df["date"])
    df = df[df["date"] >= "1996-01-01"]
    return pl.from_pandas(df[["date", "close", "volume"]]).sort("date")


def load_div_tr() -> pl.DataFrame:
    df = pd.read_parquet(ROOT / "data" / ".scratch" / "divyield" / "H00922_csindex_tr.parquet")
    df = df.rename(columns={"日期": "date", "收盘": "close", "成交量": "volume"})
    df["date"] = pd.to_datetime(df["date"])
    df = df[df["date"] >= "1996-01-01"]
    return pl.from_pandas(df[["date", "close", "volume"]]).sort("date")


frames: dict[str, pl.DataFrame] = {s: load_idx(s) for s in ALL if s != "H00922"}
frames["000001.SH"] = load_idx("000001.SH")
frames["H00922"] = load_div_tr()

# 每个序列：日期 → 位置、收盘
series: dict[str, dict] = {}
for sym, f in frames.items():
    dates = [str(d)[:10] for d in f["date"].to_list()]
    series[sym] = {"dates": dates, "pos": {d: i for i, d in enumerate(dates)},
                   "close": f["close"].to_numpy().astype(float)}


def pct(v) -> str:
    return f"{v:+8.1%}" if v is not None else f"{'—':>9}"


def fwd(sym: str, date: str, h: int = 20) -> float | None:
    s = series[sym]
    i = s["pos"].get(date)
    if i is None or i + h >= len(s["close"]):
        return None
    return float(s["close"][i + h] / s["close"][i] - 1)


# ── 上证时钟 ──
clock = Lifecycle("000001.SH", frames["000001.SH"], 0.25, with_stats=False)
cdates = clock.dates
cpos = {d: i for i, d in enumerate(cdates)}
states = [p.state for p in clock.points]
TOP_NOW = cpos["2026-05-13"]
NOW = len(cdates) - 1
PHASE = NOW - TOP_NOW

cycles = []
for c in clock.cycles:
    top_i = c.up.end.index
    bot_i = c.dn.end.index if (c.dn and c.dn.end) else None
    cycles.append({"no": c.no, "top": c.up.end.date, "top_i": top_i,
                   "bottom": c.dn.end.date if (c.dn and c.dn.end) else None,
                   "bottom_i": bot_i,
                   "complete": c.complete,
                   "dn_months": c.dn.months if c.dn else None})

print(f"# 上证顶 {cdates[TOP_NOW]}  当前 {cdates[NOW]}  顶后 {PHASE} 个交易日；"
      f"顶后 20 日 ≈ 2027-01-11 前后\n")

# ── 1. phase_aligned ──
rows = []
for cyc in cycles:
    j = cyc["top_i"] + PHASE
    if j + 20 >= len(cdates):
        continue
    if cyc["bottom_i"] is not None and j > cyc["bottom_i"]:
        rows.append({"no": cyc["no"], "top": cyc["top"], "state": "已见底",
                     **{s: None for s in ALL}, "ofs": None, "dfs": None, "spread": None})
        continue
    d = cdates[j]
    vals = {s: fwd(s, d) for s in ALL}
    ofs = [vals[s] for s in OFFENSE if vals[s] is not None]
    dfs = [vals[s] for s in DEFENSE if vals[s] is not None]
    rows.append({"no": cyc["no"], "top": cyc["top"], "state": states[j], "date": d,
                 **vals,
                 "ofs": sum(ofs) / len(ofs) if ofs else None,
                 "dfs": sum(dfs) / len(dfs) if dfs else None,
                 "spread": (sum(ofs) / len(ofs) - sum(dfs) / len(dfs)) if ofs and dfs else None})

print("## 1. 相位对齐：每个轮次「顶后 %d 日」之后 20 日" % PHASE)
hdr = f"{'轮':>2} {'顶':<11} {'状态':<6} " + " ".join(f"{n:>9}" for n in ALL.values()) + f" {'进攻':>8} {'防守':>8} {'差':>8}"
print(hdr)
for r in rows:
    if r["state"] == "已见底":
        print(f"{r['no']:>2} {r['top']:<11} {'已见底':<6}  —— 顶后 {PHASE} 日已在下一轮上行段内")
        continue
    cells = " ".join(pct(r.get(s)) for s in ALL)
    print(f"{r['no']:>2} {r['top']:<11} {r['state']:<6} {cells} "
          f"{pct(r['ofs'])} {pct(r['dfs'])} {pct(r['spread'])}")

# ── 2. segment ──
print("\n## 2. 段匹配：顶后 100~180 日、回撤 −20%~−10%、上证=顶部形成（每轮均值，一轮一票）")
seg_rows = []
for cyc in cycles:
    t0, t1 = cyc["top_i"] + 100, min(cyc["top_i"] + 180, len(cdates) - 1)
    if cyc["bottom_i"] is not None:
        t1 = min(t1, cyc["bottom_i"])
    idxs = [i for i in range(t0, t1 + 1)
            if states[i] == "top_forming"
            and -0.20 <= clock.close[i] / clock.close[cyc["top_i"]] - 1 <= -0.10]
    if not idxs:
        continue
    means = {}
    for s in ALL:
        vs = [fwd(s, cdates[i]) for i in idxs]
        vs = [v for v in vs if v is not None]
        means[s] = sum(vs) / len(vs) if vs else None
    ofs = [means[s] for s in OFFENSE if means[s] is not None]
    dfs = [means[s] for s in DEFENSE if means[s] is not None]
    seg_rows.append({"no": cyc["no"], "top": cyc["top"], "days": len(idxs), **means,
                     "ofs": sum(ofs) / len(ofs) if ofs else None,
                     "dfs": sum(dfs) / len(dfs) if dfs else None,
                     "spread": (sum(ofs) / len(ofs) - sum(dfs) / len(dfs)) if ofs and dfs else None})
print(f"{'轮':>2} {'顶':<11} {'天':>3} " + " ".join(f"{n:>9}" for n in ALL.values()) + f" {'进攻':>8} {'防守':>8} {'差':>8}")
for r in seg_rows:
    cells = " ".join(pct(r.get(s)) for s in ALL)
    print(f"{r['no']:>2} {r['top']:<11} {r['days']:>3} {cells} "
          f"{pct(r['ofs'])} {pct(r['dfs'])} {pct(r['spread'])}")


def med(vs):
    vs = [v for v in vs if v is not None]
    return (sorted(vs)[len(vs) // 2] if len(vs) % 2 else
            (sorted(vs)[len(vs) // 2 - 1] + sorted(vs)[len(vs) // 2]) / 2) if vs else None


print("\n   中位（仅列 n）：", {k: (med([r[k] for r in seg_rows]), sum(1 for r in seg_rows if r[k] is not None)) for k in ["ofs", "dfs", "spread"]})

# ── 3. cross_state ──
print("\n## 3. 交叉状态：上证=顶部形成 且 中证500=底部形成")
lc500 = Lifecycle("000905.SH", frames["000905.SH"], 0.25, with_stats=False)
st500 = {d: p.state for d, p in zip(lc500.dates, lc500.points)}
hits = [i for i, d in enumerate(cdates)
        if states[i] == "top_forming" and st500.get(d) == "bottom_forming"]
# 60 交易日去重
uniq, last = [], -10**9
for i in hits:
    if i - last >= 60:
        uniq.append(i)
        last = i
print(f"   原始命中 {len(hits)} 天，60 日去重后 {len(uniq)} 天：", [cdates[i] for i in uniq])

# 按轮次归并
by_cycle: dict[int, list[int]] = {}
for i in uniq:
    cyc = next((c for c in cycles if c["top_i"] < i and (c["bottom_i"] is None or i <= c["bottom_i"] + 60)), None)
    by_cycle.setdefault(cyc["no"] if cyc else 0, []).append(i)
print(f"{'轮':>2} {'样本日':<40} " + " ".join(f"{n:>9}" for n in ALL.values()) + " 新低?")
for no, idxs in sorted(by_cycle.items()):
    vs = {}
    for s in ALL:
        xs = [fwd(s, cdates[i]) for i in idxs]
        xs = [x for x in xs if x is not None]
        vs[s] = sum(xs) / len(xs) if xs else None
    # 中证500 在这 20 日内是否跌破当时的低点
    s5 = series["000905.SH"]
    made_low = []
    for i in idxs:
        d = cdates[i]
        p = s5["pos"].get(d)
        if p is None or p + 20 >= len(s5["close"]):
            continue
        base = lc500.close[p]
        made_low.append(min(s5["close"][p:p + 21]) < base)
    cells = " ".join(pct(vs[s]) for s in ALL)
    print(f"{no:>2} {','.join(cdates[i] for i in idxs):<40} {cells} "
          f"{sum(made_low)}/{len(made_low)}")

# ── 4. 连续下跌后 ──
print("\n## 4. 「20 日跌幅 ≤ −8% 且 上证=顶部形成」之后 20 日（每轮均值）")
leg_rows = []
for cyc in cycles:
    t0 = max(cyc["top_i"], 21)
    t1 = cyc["bottom_i"] if cyc["bottom_i"] is not None else len(cdates) - 1
    idxs = [i for i in range(t0, t1 + 1)
            if states[i] == "top_forming" and clock.close[i] / clock.close[i - 20] - 1 <= -0.08]
    if not idxs:
        continue
    vs = {}
    for s in ALL:
        xs = [fwd(s, cdates[i]) for i in idxs]
        xs = [x for x in xs if x is not None]
        vs[s] = sum(xs) / len(xs) if xs else None
    leg_rows.append({"no": cyc["no"], "top": cyc["top"], "days": len(idxs), **vs})
print(f"{'轮':>2} {'顶':<11} {'天':>3} " + " ".join(f"{n:>9}" for n in ALL.values()))
for r in leg_rows:
    cells = " ".join(pct(r.get(s)) for s in ALL)
    print(f"{r['no']:>2} {r['top']:<11} {r['days']:>3} {cells}")

# ── 5. 无条件基线 ──
print("\n## 5. 无条件 20 日基线（各自全样本 / 2015 后）")
for s, name in ALL.items():
    cl = series[s]["close"]
    full = [cl[i + 20] / cl[i] - 1 for i in range(len(cl) - 20)]
    dates = series[s]["dates"]
    i2015 = next((i for i, d in enumerate(dates) if d >= "2015-01-01"), 0)
    post = [cl[i + 20] / cl[i] - 1 for i in range(i2015, len(cl) - 20)]
    print(f"{name:<10} 全样本 n={len(full):5d} 中位 {med(full):+.2%} 上涨 {sum(1 for x in full if x>0)/len(full):.0%} | "
          f"2015+ n={len(post):4d} 中位 {med(post):+.2%} 上涨 {sum(1 for x in post if x>0)/len(post):.0%}")



# ── 6. 当前配置检验：进攻已见底反弹 + 防守仍在高位 ──
print("\n## 6. 配置匹配：中证500=底部形成 且 自 60 日低点反弹≥8% 且 红利距 250 日高 > −10%")
div = series["H00922"]
s5 = series["000905.SH"]
cfg = []
for i, d in enumerate(cdates):
    if i < 260 or states[i] != "top_forming":
        continue
    p5 = s5["pos"].get(d)
    if p5 is None or p5 < 260:
        continue
    if st500.get(d) != "bottom_forming":
        continue
    lo60 = min(s5["close"][p5 - 60:p5 + 1])
    if s5["close"][p5] / lo60 - 1 < 0.08:
        continue
    pd_ = div["pos"].get(d)
    if pd_ is None or pd_ < 260:
        continue
    if div["close"][pd_] / max(div["close"][pd_ - 250:pd_ + 1]) - 1 <= -0.10:
        continue
    cfg.append(i)
uniq2, last = [], -10**9
for i in cfg:
    if i - last >= 60:
        uniq2.append(i)
        last = i
print(f"   原始 {len(cfg)} 天，60 日去重后 {len(uniq2)} 天：", [cdates[i] for i in uniq2])
for i in uniq2:
    vals = {s_: fwd(s_, cdates[i]) for s_ in ALL}
    print(f"   {cdates[i]}  " + " ".join(f"{k}={pct(v).strip()}" for k, v in vals.items()))

# ── 7. 价差基线（进攻等权 − 防守等权）──
print("\n## 7. 20 日价差基线：进攻等权 − 防守等权")
common = [d for d in cdates if all(d in series[s_]["pos"] for s_ in ALL)]
sp = []
for k in range(len(common) - 20):
    d0, d1 = common[k], common[k + 20]
    o = [series[s_]["close"][series[s_]["pos"][d1]] / series[s_]["close"][series[s_]["pos"][d0]] - 1 for s_ in OFFENSE]
    f = [series[s_]["close"][series[s_]["pos"][d1]] / series[s_]["close"][series[s_]["pos"][d0]] - 1 for s_ in DEFENSE]
    sp.append(sum(o) / len(o) - sum(f) / len(f))
print(f"   n={len(sp)} 中位 {med(sp):+.2%} 均值 {sum(sp)/len(sp):+.2%} 正比例 {sum(1 for x in sp if x>0)/len(sp):.0%}")


# ── 8. 上证同位置（回撤 −20%~−10%、距顶 5~9 月）之后 20 日的「路径形状」──
print("\n## 8. 上证同位置样本：未来 20 日是创新低还是横住")
pos_hits = []
for i, d in enumerate(cdates):
    if states[i] != "top_forming" or i < 130:
        continue
    pt = clock.points[i]
    dd = clock.close[i] / pt.high_px - 1
    months = (i - pt.high_index) / 21.0
    if not (-0.20 <= dd <= -0.10 and 5.0 <= months <= 9.0):
        continue
    pos_hits.append(i)
uniq3, last = [], -10**9
for i in pos_hits:
    if i - last >= 60:
        uniq3.append(i); last = i
print(f"   原始 {len(pos_hits)} 天，60 日去重 {len(uniq3)} 天")
print(f"   {'日期':<11} {'未来20日':>9} {'20日内最深':>10} {'破前20日低':>8}")
newlow = 0
for i in uniq3:
    if i + 20 >= len(cdates):
        continue
    f20 = clock.close[i + 20] / clock.close[i] - 1
    mn = min(clock.close[i:i + 21]) / clock.close[i] - 1
    base = min(clock.close[i - 20:i + 1])
    broke = min(clock.close[i + 1:i + 21]) < base
    newlow += broke
    print(f"   {cdates[i]:<11} {f20:+9.1%} {mn:+10.1%} {('是' if broke else '否'):>8}")
print(f"   20 日内跌破前 20 日低点：{newlow}/{len([i for i in uniq3 if i+20<len(cdates)])}")

json.dump({"phase": PHASE, "phase_aligned": rows, "segment": seg_rows,
           "cross_state": {str(k): [cdates[i] for i in v] for k, v in by_cycle.items()},
           "leg": leg_rows},
          open(OUT / "result.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"\n写出 {OUT/'result.json'}")
