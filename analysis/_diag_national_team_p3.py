"""证伪检验 2：把「托底痕迹」与「beta 效应」分开。

上一轮的 large_ex_small 在跌日为 +0.91pp、涨日为 -0.83pp（2026），
2015 为 +1.07 / -1.06 —— 几乎完全对称。

对称 = 大市值天然低 beta 的机械结果，不是单向买盘。
托底的正确判据是**不对称**：跌日抗跌，而涨日不落后（或落后更少）。

检验：
  S1. 不对称度 = E[large_ex_small | 极端跌] + E[large_ex_small | 极端涨]
      纯 beta ⇒ 0；托底 ⇒ 显著 > 0
  S2. 个股层面 beta 调整后的残差，按市值分组看极端跌日
  S3. 事件研究：极端跌日后 1/3/5 日反弹（托底应压低后续反弹，因为没有超跌）
  S4. 行业层面：2015-07-06 那一周银行/保险/石油是否异常（「过程可见」的检验）
  S5. 小市值流动性：成交额集中度、小盘相对强弱、缩量期表现
"""
from __future__ import annotations

import numpy as np
import pandas as pd

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
RES = ROOT / "data" / "research" / "national_team"


def load_metrics(name: str) -> pd.DataFrame:
    df = pd.read_parquet(RES / f"metrics_{name}.parquet")
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").reset_index(drop=True)


def s1_asymmetry(m: pd.DataFrame, label: str, col: str = "large_ex_small") -> dict:
    d = m.dropna(subset=[col]).copy()
    down = d.loc[d.med_ret < -0.01, col] * 100
    up = d.loc[d.med_ret > 0.01, col] * 100
    mid = d.loc[d.med_ret.abs() <= 0.005, col] * 100

    # 纯 beta 对称：down + up ≈ 0
    asym = down.mean() + up.mean()

    # bootstrap 置信区间
    rng = np.random.default_rng(7)
    boots = []
    for _ in range(5000):
        a = rng.choice(down.values, len(down))
        b = rng.choice(up.values, len(up))
        boots.append(a.mean() + b.mean())
    lo, hi = np.percentile(boots, [2.5, 97.5])

    return {
        "period": label,
        "n_down": len(down), "n_up": len(up), "n_mid": len(mid),
        "down_mean_pp": round(down.mean(), 3),
        "up_mean_pp": round(up.mean(), 3),
        "mid_mean_pp": round(mid.mean(), 3),
        "asymmetry_pp": round(asym, 3),
        "asym_ci_lo": round(lo, 3),
        "asym_ci_hi": round(hi, 3),
        "asym_p_gt0": round(float((np.array(boots) <= 0).mean()), 4),
    }


def s3_rebound(m: pd.DataFrame, label: str) -> pd.DataFrame:
    """极端跌日（中位 < -1.5%）之后 1/3/5 日的中位收益。"""
    d = m.copy()
    d["fwd1"] = d.med_ret.shift(-1)
    d["fwd3"] = d.med_ret.shift(-1).rolling(3).sum().shift(-2)
    d["fwd5"] = d.med_ret.shift(-1).rolling(5).sum().shift(-4)
    ev = d[d.med_ret < -0.015].dropna(subset=["fwd1"])
    return pd.DataFrame({
        "period": [label],
        "events": [len(ev)],
        "fwd1_med_pp": [round(ev.fwd1.median() * 100, 3)],
        "fwd3_med_pp": [round(ev.fwd3.median() * 100, 3)],
        "fwd5_med_pp": [round(ev.fwd5.median() * 100, 3)],
        "fwd1_pos_rate": [round((ev.fwd1 > 0).mean() * 100, 1)],
    })


def s5_liquidity(m: pd.DataFrame, label: str) -> None:
    print(f"\n--- {label} 流动性结构 ---")
    d = m.dropna(subset=["amt_ratio"]).copy()
    # 缩量期（amt_ratio < 0.85）vs 放量期
    thin = d[d.amt_ratio < 0.85]
    fat = d[d.amt_ratio > 1.15]
    print(f"  缩量日 n={len(thin)}  中位收益={thin.med_ret.median()*100:+.3f}%  "
          f"large_ex_small={thin.large_ex_small.mean()*100:+.3f}pp  conc_top50={thin.conc_top50.mean()*100:.2f}%")
    print(f"  放量日 n={len(fat)}  中位收益={fat.med_ret.median()*100:+.3f}%  "
          f"large_ex_small={fat.large_ex_small.mean()*100:+.3f}pp  conc_top50={fat.conc_top50.mean()*100:.2f}%")
    # 集中度趋势
    x = np.arange(len(d))
    slope = np.polyfit(x, d.conc_top50.values, 1)[0] * 250 * 100
    print(f"  conc_top50 年化漂移 = {slope:+.2f} pp/年")


def main() -> None:
    pd.set_option("display.width", 240)
    m15 = load_metrics("2015")
    m26 = load_metrics("2026")

    print("=" * 96)
    print("S1. 不对称度检验：托底 vs beta")
    print("=" * 96)
    rows = [s1_asymmetry(m15, "2015 股灾窗口"),
            s1_asymmetry(m26, "2025-11~2026-12")]
    df = pd.DataFrame(rows)
    print(df.to_string(index=False))
    print("\n  读法：asymmetry = down_mean + up_mean。纯 beta 效应应 ≈ 0；")
    print("        托底（单向买盘）应显著 > 0。asym_p_gt0 是 asymmetry<=0 的 bootstrap 概率。")

    print("\n" + "=" * 96)
    print("S3. 极端跌日后的反弹（托底会压低反弹，因为没有超跌）")
    print("=" * 96)
    rb = pd.concat([s3_rebound(m15, "2015"), s3_rebound(m26, "2026")], ignore_index=True)
    print(rb.to_string(index=False))

    print("\n" + "=" * 96)
    print("S5. 流动性结构")
    print("=" * 96)
    s5_liquidity(m15, "2015 股灾窗口")
    s5_liquidity(m26, "2025-11~2026-12")

    print("\n" + "=" * 96)
    print("S1b. 极端日明细：2026 最极端 10 天，看 large_ex_small 与 up_ratio")
    print("=" * 96)
    e = m26.nsmallest(10, "med_ret")[["date", "med_ret", "up_ratio", "large_ex_small", "conc_top50", "amt_ratio"]]
    print(e.to_string(index=False))

    print("\n" + "=" * 96)
    print("S1c. 对照：2026 最极端上涨 10 天")
    print("=" * 96)
    e2 = m26.nlargest(10, "med_ret")[["date", "med_ret", "up_ratio", "large_ex_small", "conc_top50", "amt_ratio"]]
    print(e2.to_string(index=False))


if __name__ == "__main__":
    main()
