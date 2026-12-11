"""合并：ETF 短期指标 + 它真正跟踪指数的 5 年锚，产出最终清单。

优先用「指数锚」（ETF 实际跟踪的东西，最准）；
指数锚缺失（980xxx 新代码新浪取不到）时回落到「行业锚」，并标注来源。
相关性 <0.8 的匹配不可信，标注出来。
"""
from __future__ import annotations

import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "data" / "research" / "national_team"


def main() -> None:
    pd.set_option("display.width", 300)
    pd.set_option("display.max_rows", 300)

    etf = pd.read_parquet(RES / "etf_anchor_list.parquet")
    m = pd.read_parquet(RES / "etf_index_map.parquet")
    ia = pd.read_parquet(RES / "index_anchor_5y.parquet")

    # 只保留主题类、五条全过
    ok5 = etf[["过1_价格", "过2_额", "过3_振幅", "过4_占比", "过5_出清"]].all(axis=1)
    base = etf[(etf["cls"] == "theme") & ok5].copy()

    out = base.merge(m[["etf", "index", "corr", "idx_name", "idx_120日超额%",
                        "idx_120日跑赢%", "idx_有锚", "idx_120日均值%",
                        "idx_120日正收益%"]],
                     left_on="symbol", right_on="etf", how="left")

    # 指数锚缺失时回落行业锚
    # 判据改为「绝对」优先：单标的 T 只持有这一只 ETF，不持有基准，
    # 所以「跌 20% 后 120 日能不能涨回来」比「跑不跑赢沪深300」更相关。
    # 中证煤炭就是典型：超额 +5.7pp/跑赢 50%（不过超额线），但绝对 +8.0%/正收益 64%（过线）。
    def anchor_row(r):
        if pd.notna(r["idx_120日均值%"]):
            abs_ok = (r["idx_120日均值%"] > 0) and (r["idx_120日正收益%"] >= 60)
            ex_ok = (r["idx_120日超额%"] > 0) and (r["idx_120日跑赢%"] >= 60)
            return pd.Series({
                "锚源": "指数",
                "锚绝对%": r["idx_120日均值%"], "锚正收益率%": r["idx_120日正收益%"],
                "锚超额pp": r["idx_120日超额%"], "锚跑赢%": r["idx_120日跑赢%"],
                "锚": bool(abs_ok or ex_ok),
                "锚类型": "绝对" if abs_ok else ("仅超额" if ex_ok else "无"),
                "锚指数": r["idx_name"],
            })
        return pd.Series({
            "锚源": "行业兜底",
            "锚绝对%": r["120日均值%"] if "120日均值%" in r else float("nan"),
            "锚正收益率%": r["120日正收益%"] if "120日正收益%" in r else float("nan"),
            "锚超额pp": r["120日超额pp"], "锚跑赢%": r["跑赢率%"],
            "锚": r["锚判定"] == "有锚",
            "锚类型": "绝对" if r["锚判定"] == "有锚" else "无",
            "锚指数": r["ind"],
        })

    out = pd.concat([out, out.apply(anchor_row, axis=1)], axis=1)
    out["匹配可信"] = out["corr"].fillna(0) >= 0.90

    # 分档（与 v3 一致，按 5 日浮亏 P90）
    def grade(r):
        dd = r["5日浮亏P90%"]
        if dd > -6:
            g = "A"
        elif dd > -9:
            g = "B"
        elif dd > -12:
            g = "C"
        else:
            g = "D"
        if not r["锚"]:
            return g + "·无锚"
        if not r["匹配可信"]:
            return g + "·匹配弱"
        return g

    out["档"] = out.apply(grade, axis=1)
    out = out.sort_values(["5日浮亏P90%", "日均额亿"], ascending=[False, False])

    cols = ["档", "symbol", "name", "价格", "日均额亿", "20日振幅%",
            "5日浮亏P90%", "未出清最深%", "锚指数", "锚绝对%", "锚正收益率%",
            "锚超额pp", "锚跑赢%", "锚类型", "corr"]
    print("=" * 150)
    print(f"最终清单（{len(out)} 只：主题类 + v2 五条全过）· 档位按 5 日浮亏 P90")
    print("=" * 150)
    print(out[cols].to_string(index=False))

    print("\n" + "=" * 150)
    print("按档汇总")
    print("=" * 150)
    print(out["档"].value_counts().to_string())

    good = out[out["档"].str.match(r"^[ABC]$")]
    print(f"\n可做（A/B/C 且 有锚 且 匹配可信）{len(good)} 只：")
    if len(good):
        print(good[cols].to_string(index=False))

    out.to_parquet(RES / "etf_final_list.parquet", index=False)

    # 指数锚全表顺便存一份可读版
    ia.sort_values("120日超额%", ascending=False).to_csv(
        RES / "index_anchor_5y.csv", index=False, encoding="utf-8-sig")
    print(f"\n[saved] {RES / 'etf_final_list.parquet'} / index_anchor_5y.csv")


if __name__ == "__main__":
    main()
