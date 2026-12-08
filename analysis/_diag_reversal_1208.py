"""临时诊断 v2：口径修正（up_ratio 为涨跌家数比），前瞻用中位涨幅。"""
import duckdb
import pandas as pd

pd.set_option("display.width", 200)
con = duckdb.connect()
df = con.sql(
    "select date,state,score,limit_up,limit_down,up_ratio,median_pct,"
    "above_ma20_pct,total_amount,strong_down_pct,seal_rate,max_consecutive,first_board "
    "from read_parquet('data/regime_history/part.parquet') order by date"
).to_df()
df["date"] = pd.to_datetime(df["date"])
# 涨跌家数比 -> 上涨占比
df["up_pct"] = df["up_ratio"] / (1 + df["up_ratio"])
for i in range(1, 11):
    df[f"m{i}"] = df["median_pct"].shift(-i)
df["cum3"] = df["m1"] + df["m2"] + df["m3"]
df["cum5"] = sum(df[f"m{i}"] for i in range(1, 6))
df["prev_pct"] = df["up_pct"].shift(1)
df["prev_med"] = df["median_pct"].shift(1)

print("=" * 100)
print("【今日快照】2026-12-08 上午（盘中快照，非收盘）")
print("  上证 +0.88%  深成 +1.74%  创业板 +1.96%  科创综指 +3.72%")
print("  上涨 5150 / 下跌 385 → up_pct 92.3%   中位 +3.06%")
print("  涨停 86 / 炸板 17 / 跌停 11 / 封板率 83.5%  最高连板 3（仅3只）")
print("=" * 100)

def report(name, mask, extra=None):
    ev = df[mask].copy()
    print(f"\n### {name}   n={len(ev)}")
    if not len(ev):
        return ev
    for c, lab in [("median_pct", "当日中位"), ("m1", "次日中位"), ("cum3", "后3日累计"), ("cum5", "后5日累计")]:
        s = ev[c].dropna()
        if not len(s):
            continue
        print(f"  {lab:8s} n={len(s):4d} mean={s.mean()*100:+6.2f}%  med={s.median()*100:+6.2f}%  "
              f"正比例={(s>0).mean()*100:5.1f}%  p10={s.quantile(.1)*100:+6.2f}%  p90={s.quantile(.9)*100:+6.2f}%")
    return ev

# A: 昨弱今暴涨（宽度反转）
report("A 前日 up_pct<=35% 且 今日 up_pct>=90%",
       (df["prev_pct"] <= 0.35) & (df["up_pct"] >= 0.90))

# B: 昨弱 + 今普涨 + 高标断层（最高连板<=3 且 涨停>=70）
report("B 同上 + 涨停>=70 且 最高连板<=3（无高度普涨）",
       (df["prev_pct"] <= 0.35) & (df["up_pct"] >= 0.90) &
       (df["limit_up"] >= 70) & (df["max_consecutive"] <= 3))

# C: 无高度普涨（不看前一日）
evc = report("C 涨停>=70 且 最高连板<=3（不看前一日）",
             (df["limit_up"] >= 70) & (df["max_consecutive"] <= 3))

# D: 昨弱今暴涨 + 前日中位跌幅<=-1%（更狠的杀跌）
report("D 前日 up_pct<=35% 且 前日中位<=-1% 且 今日 up_pct>=90%",
       (df["prev_pct"] <= 0.35) & (df["prev_med"] <= -0.010) & (df["up_pct"] >= 0.90))

print("\n" + "=" * 100)
print("### C 条件近期个案（2024 起，看当时后续如何走）")
if len(evc):
    print(evc[evc["date"] >= "2024-01-01"][
        ["date", "state", "score", "limit_up", "max_consecutive", "median_pct", "m1", "cum3", "cum5"]
    ].to_string(index=False))
