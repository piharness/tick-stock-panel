"""按每只候选 ETF 重算回归锚，产出可交易清单。

口径说明（重要）：
  - 短期指标（价格/日均额/振幅/出清）用 ETF 自身 13 个月日线。
  - 回归锚用该 ETF 所映射行业的 2021-2026 合成指数（个股等权平均合成）。
    ETF 与行业不是一一对应（跟踪指数成分不同），这是**代理口径**，不是 ETF 净值。
  - 出清用 0.8% 目标、60 日窗口、high 判成交。
"""
from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
ETF = str(DATA / "kline_etf_daily" / "date=*" / "part.parquet")
INST_ETF = str(DATA / "instruments_etf" / "*.parquet")

TARGET = 0.008
MAX_HOLD = 60

BOND = ["债", "短融", "日利", "添益", "国开", "政金", "信用", "货币", "现金"]
BROAD = ["沪深300", "上证50", "中证500", "中证1000", "中证2000", "中证A500", "A500",
         "创业板", "科创50", "科创100", "科创200", "双创", "深证100", "上证180",
         "中证800", "中证100", "中证全指", "上证综指", "深证成指", "国证2000", "科创综指",
         "MSCI", "中证A50", "亚太精选"]
XFER = ["港股", "恒生", "中韩", "纳指", "标普", "德国", "日经", "法国", "东南亚",
        "中概", "美国", "日本", "越南", "印度", "沙特", "纳斯达克", "道琼斯", "巴西"]
COMM = ["黄金", "白银", "豆粕", "原油", "有色期货", "能化", "农产品", "铜期货", "铝期货", "金ETF"]
STYLE = ["红利", "价值", "成长", "低波", "国企", "科技ETF", "科创创业"]

# 关键词 → 同花顺行业（顺序敏感：先匹配更具体的前缀）
MAP: list[tuple[str, str]] = [
    ("半导体设备", "半导体-半导体设备"),
    ("科创半导体设备", "半导体-半导体设备"),
    ("科创半导体", "半导体-半导体材料"),
    ("芯片设计", "半导体-数字芯片设计"),
    ("科创芯片", "半导体-数字芯片设计"),
    ("芯片", "半导体-数字芯片设计"),
    ("半导体", "半导体-数字芯片设计"),
    ("通信", "通信设备-通信网络设备及器件"),
    ("证券", "证券"),
    ("券商", "证券"),
    ("稀有金属", "小金属-其他小金属"),
    ("稀土", "小金属-其他小金属"),
    ("工业有色", "工业金属-铜"),
    ("有色金属", "工业金属-铜"),
    ("有色", "工业金属-铜"),
    ("航天", "军工装备-航天装备"),
    ("卫星", "军工装备-航天装备"),
    ("军工", "军工装备-航空装备"),
    ("机器人", "自动化设备-机器人"),
    ("工业母机", "通用设备-机床工具"),
    ("煤炭", "煤炭开采加工-煤炭开采"),
    ("人工智能", "IT服务"),
    ("AI人工", "IT服务"),
    ("云计算", "IT服务"),
    ("游戏", "游戏"),
    ("储能电池", "电池-锂电池"),
    ("电池", "电池-锂电池"),
    ("新能源车", "汽车整车-乘用车"),
    ("新能源", "电池-锂电池"),
    ("电网设备", "电网设备-输变电设备"),
    ("消费电子", "消费电子-消费电子零部件及组装"),
    ("电力", "电力-火电"),
    ("石油", "油气开采及服务-油气开采"),
    ("钢铁", "钢铁-普钢"),
    ("银行", "银行-股份制银行"),
    ("房地产", "房地产-住宅开发"),
    ("工程机械", "工程机械"),
    ("能源化工", "化学原料-煤化工"),
    ("能源", "煤炭开采加工-煤炭开采"),
]


def classify(name: str) -> tuple[str, str | None]:
    if not isinstance(name, str):
        return "other", None
    if any(k in name for k in BOND):
        return "bond", None
    if any(k in name for k in XFER):
        return "cross", None
    if any(k in name for k in COMM):
        return "comm", None
    if any(k in name for k in BROAD):
        return "broad", None
    for kw, ind in MAP:
        if kw in name:
            return "theme", ind
    if any(k in name for k in STYLE):
        return "style", None
    return "theme", None


def etf_metrics() -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    df = con.execute(f"""
        select e.symbol, i.name, e.date, e.open, e.high, e.low, e.close, e.amount
        from read_parquet('{ETF}') e
        left join read_parquet('{INST_ETF}') i on i.symbol = e.symbol
        order by e.symbol, e.date
    """).df()
    con.close()
    df["date"] = pd.to_datetime(df["date"])

    rows = []
    for sym, sub in df.groupby("symbol", sort=False):
        sub = sub.sort_values("date").reset_index(drop=True)
        if len(sub) < 200:
            continue
        name = sub.name.iloc[0]
        cls, ind = classify(name)
        cur_price = float(sub.close.iloc[-1])

        # ---- 份额拆分的复权 ----
        # ETF 有 10% 涨跌停，单日 |涨跌| > 15% 只可能是份额拆分（2026 年这批 ETF 多次拆分：
        # 515880 1拆3、588890 1拆2后再1拆3、159995 1拆2、512480 1拆2）。
        # 不复权会把拆分日算成「暴跌 + 反弹」，凭空造出 −80% 深套与 100% 出清率。
        raw = sub[["open", "high", "low", "close"]].copy()
        chg = raw["close"].pct_change()
        factor = pd.Series(1.0, index=raw.index)
        for i in np.where(chg.abs() > 0.15)[0]:
            factor.iloc[:i] *= raw["close"].iloc[i] / raw["close"].iloc[i - 1]
        adj = raw.mul(factor, axis=0)
        sub[["open", "high", "low", "close"]] = adj

        amp = ((sub.high - sub.low) / sub.close.shift(1).fillna(sub.close)).dropna()
        amp20 = amp.tail(20).median()
        share15 = (amp > 0.015).tail(60).mean()

        # 0.8% 出清模拟
        highs, closes, lows = sub.high.values, sub.close.values, sub.low.values
        n = len(sub)
        clears, worst_un, dd5 = [], [], []
        for i in range(n - 1):
            entry = closes[i]
            tp = entry * (1 + TARGET)
            end = min(i + 1 + MAX_HOLD, n)
            hit, worst = None, 0.0
            for j in range(i + 1, end):
                if lows[j] / entry - 1 < worst:
                    worst = lows[j] / entry - 1
                if highs[j] >= tp:
                    hit = j - i
                    break
            # 买入后 5 日内最大浮亏（不看出清与否）—— 这是 T 策略的真实体验
            w5 = min(0.0, float(np.min(lows[i + 1:min(i + 6, n)]) / entry - 1))
            dd5.append(w5)
            if hit is not None:
                clears.append(hit)
            else:
                worst_un.append(worst)
        arr = np.array(clears, dtype=float)
        ok = arr[~np.isnan(arr)]

        rows.append({
            "symbol": sym, "name": name, "cls": cls, "ind": ind,
            "价格": round(cur_price, 3),
            "复权倍数": round(float(factor.iloc[0]), 2),
            # 0.8% 目标在 tick=0.001 下需要多少 tick；<4 tick 说明这个价差挂不出来
            "tick数@0.8%": round(cur_price * TARGET / 0.001, 1),
            "日均额亿": round(float(sub.amount.mean()) / 1e8, 2),
            "20日振幅%": round(float(amp20) * 100, 2),
            "60日振幅>1.5%占比%": round(float(share15) * 100, 1),
            "出清率%": round(len(ok) / len(arr) * 100, 1) if len(arr) else np.nan,
            "出清中位天": round(float(np.median(ok)), 1) if len(ok) else np.nan,
            "未出清最深%": round(min(worst_un) * 100, 1) if worst_un else 0.0,
            "5日浮亏中位%": round(float(np.median(dd5)) * 100, 1),
            "5日浮亏P90%": round(float(np.percentile(dd5, 10)) * 100, 1),
        })
    return pd.DataFrame(rows)


def anchor_table() -> pd.DataFrame:
    a21 = pd.read_parquet(DATA / "research" / "national_team" / "industry_anchor_2021.parquet")
    a05 = pd.read_parquet(DATA / "research" / "national_team" / "industry_anchor_2005.parquet")
    a21 = a21.set_index("行业")
    a05 = a05.set_index("行业")
    return a21, a05


def main() -> None:
    pd.set_option("display.width", 300)
    pd.set_option("display.max_rows", 300)

    m = etf_metrics()
    a21, a05 = anchor_table()

    def get_anchor(ind: str | None) -> tuple[str, float, float, str]:
        if not ind:
            return ("—", np.nan, np.nan, "无行业映射")
        if ind in a21.index:
            r = a21.loc[ind]
            return ("21-26", r["120日超额%"], r["120日跑赢%"],
                    "有锚" if (r["120日超额%"] > 0 and r["120日跑赢%"] >= 60) else "无锚")
        if ind in a05.index:
            r = a05.loc[ind]
            return ("仅05", r["120日超额%"], r["120日跑赢%"], "近5年无跌20%样本")
        return ("—", np.nan, np.nan, "行业无样本")

    recs = []
    for _, r in m.iterrows():
        tag, ex, win, verdict = get_anchor(r["ind"])
        recs.append({"锚期": tag, "120日超额pp": ex, "跑赢率%": win, "锚判定": verdict})
    m = pd.concat([m.reset_index(drop=True), pd.DataFrame(recs)], axis=1)

    # v2 五条（第5条用 0.8% 出清中位替代 1.5%；价格门槛放宽到 0.5，
    # 因为 0.5 元上 0.8% 正好 4 个 tick，仍可精确挂出）
    m["过1_价格"] = m["价格"] >= 0.5
    m["tick够"] = m["tick数@0.8%"] >= 4
    m["过2_额"] = m["日均额亿"] >= 1.0
    m["过3_振幅"] = m["20日振幅%"] >= 2.0
    m["过4_占比"] = m["60日振幅>1.5%占比%"] >= 70.0
    m["过5_出清"] = m["出清中位天"] <= 5.0
    m["过6_锚"] = m["锚判定"] == "有锚"
    ok5 = m[["过1_价格", "过2_额", "过3_振幅", "过4_占比", "过5_出清"]].all(axis=1)

    def judge(row):
        if row["cls"] in ("bond", "cross", "comm", "broad", "style"):
            return "排除"
        if not ok5[row.name]:
            return "不做·五条不过"
        if not row["过6_锚"]:
            return "不做·无锚"
        # 按未出清最深分档：决定底仓能压多重
        # 用「买入后 5 日浮亏 P90」分档：这是你几乎必然会遇到的单次体验
        dd = row["5日浮亏P90%"]
        if dd > -6:
            return "A·可做(底仓30%)"
        if dd > -9:
            return "B·可做(底仓15%)"
        if dd > -12:
            return "C·可做(底仓8%)"
        return "D·不做(单次常亏>12%)"

    m["判定"] = m.apply(judge, axis=1)

    # ---- 输出 ----
    print("=" * 130)
    print("一、分档清单（v2 五条全过 + 有回归锚）· 档位由「未出清最深」决定")
    print("=" * 130)
    good = m[m["判定"].str.startswith(("A", "B", "C", "D"))].copy()
    good = good.sort_values("5日浮亏P90%", ascending=False)
    cols = ["判定", "symbol", "name", "价格", "tick数@0.8%", "日均额亿", "20日振幅%",
            "5日浮亏中位%", "5日浮亏P90%", "未出清最深%", "ind", "120日超额pp", "跑赢率%"]
    print(good[cols].to_string(index=False))
    print(f"\n  当前价差下可做 {int(good['判定'].str.startswith(('A','B','C')).sum())} 只")

    print("\n" + "=" * 130)
    print("二、有锚但五条不过（观察，不立即做）")
    print("=" * 130)
    obs = m[(m["锚判定"] == "有锚") & (m["判定"] != "可做") & (m["cls"] == "theme")].copy()
    if len(obs):
        obs["卡在哪"] = obs.apply(lambda r: "、".join(
            [c.split("_")[1] for c in ["过1_价格", "过2_额", "过3_振幅", "过4_占比", "过5_出清"]
             if not r[c]]), axis=1)
        print(obs[["symbol", "name", "价格", "日均额亿", "20日振幅%",
                   "60日振幅>1.5%占比%", "出清中位天", "ind", "卡在哪"]].to_string(index=False))
    else:
        print("  （无）")

    print("\n" + "=" * 130)
    print("三、五条全过但无锚（这是最容易误买的一类）")
    print("=" * 130)
    trap = m[(ok5) & (m["锚判定"] != "有锚") & (m["cls"] == "theme")].copy()
    trap = trap.sort_values("120日超额pp", ascending=False)
    print(trap[["symbol", "name", "价格", "日均额亿", "20日振幅%", "出清率%",
                "未出清最深%", "ind", "120日超额pp", "跑赢率%", "锚判定"]].to_string(index=False))
    print(f"\n  共 {len(trap)} 只 —— 短期指标漂亮，但底仓会被深套，不要碰")

    print("\n" + "=" * 130)
    print("四、每个行业只留一只（流动性最好 + 深套最浅）")
    print("=" * 130)
    gg = good[good["判定"].str.startswith(("A", "B", "C"))].copy()
    gg = gg.sort_values(["5日浮亏P90%", "日均额亿"], ascending=[False, False])
    g = gg.drop_duplicates("ind")
    print(g[["ind", "symbol", "name", "价格", "日均额亿", "20日振幅%",
             "5日浮亏中位%", "5日浮亏P90%", "未出清最深%", "120日超额pp", "跑赢率%",
             "判定"]].to_string(index=False))

    outdir = DATA / "research" / "national_team"
    m.to_parquet(outdir / "etf_anchor_list.parquet", index=False)
    print(f"\n[saved] {outdir / 'etf_anchor_list.parquet'}  ({len(m)} 只 ETF)")


if __name__ == "__main__":
    main()
