"""反推下修事件（不依赖正股日线）。

下修 vs 涨停的判别（只用转股价值 + 转债价，都是东财价值分析里的字段）：
- 下修：转股价↓、正股不动 ⇒ 转股价值跳升，但转债价被纯债价值锚住 ⇒ **转股溢价率骤降**。
- 正股涨停：转股价值与转债价**同步**跳升 ⇒ 转股溢价率≈不变。
⇒ downrev = conv_value 单日跳升 > 5% 且 转股溢价率下降 > 3 个百分点。

等价关系（用于 H2 触发线）：conv_value < 85 ⟺ 正股价 < 转股价 × 0.85。

产出：data/cb/panel.parquet（逐券逐日）· data/cb/downrev_events.parquet
用法：backend/.venv/Scripts/python.exe analysis/_cb_infer_downrev.py [--check]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "analysis"))

UNIVERSE = ROOT / "data" / "cb" / "universe.parquet"
RAW_DIR = ROOT / "data" / "cb" / "raw"
OUT_PANEL = ROOT / "data" / "cb" / "panel.parquet"
OUT_EVENTS = ROOT / "data" / "cb" / "downrev_events.parquet"

CV_TH = 0.05      # 转股价值单日跳升阈值
PREM_DROP = 3.0   # 转股溢价率下降阈值（百分点）


def load_conv() -> pd.DataFrame:
    files = sorted(RAW_DIR.glob("*.parquet"))
    if not files:
        raise SystemExit("没有转股价值缓存，先跑 _cb_fetch_conv_value.py")
    parts = [pd.read_parquet(f) for f in files]
    return pd.concat(parts, ignore_index=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只跑识别统计，不落盘")
    args = ap.parse_args()

    uni = pd.read_parquet(UNIVERSE)
    panel = load_conv()
    panel["date"] = pd.to_datetime(panel["date"])
    panel = panel.rename(columns={"close": "cb_close"})
    panel = panel.dropna(subset=["conv_value", "cb_close"]).sort_values(["code", "date"]).reset_index(drop=True)
    # 退债（404xxx）在老三板的价格占位值是 0.001，会让 forward return 除法爆炸，剔除垃圾行
    panel = panel[panel["cb_close"] >= 1.0].reset_index(drop=True)
    panel = panel.merge(uni[["code", "name", "list_date", "scale", "rating"]], on="code", how="left")

    panel["conv_value_ret"] = panel.groupby("code")["conv_value"].pct_change()
    panel["prem_drop"] = panel.groupby("code")["conv_premium"].diff()  # 百分点变化（conv_premium 已是百分数）

    # 下修事件：转股价值跳升 + 溢价率骤降
    is_dr = (panel["conv_value_ret"] > CV_TH) & (panel["prem_drop"] < -PREM_DROP)
    ev = panel[is_dr].copy()
    ev = ev[["code", "name", "date", "conv_value_ret", "prem_drop", "conv_value", "cb_close"]].reset_index(drop=True)

    n_codes = panel["code"].nunique()
    print(f"下修事件 {len(ev)} 个 / 覆盖 {n_codes} 只 / {panel['date'].min().date()}..{panel['date'].max().date()}")
    # 阈值敏感性（单边放宽）
    loose = (panel["conv_value_ret"] > 0.03) & (panel["prem_drop"] < -PREM_DROP)
    print(f"  敏感性(跳升>3%): {loose.sum()} 个")

    if not args.check:
        OUT_PANEL.parent.mkdir(parents=True, exist_ok=True)
        panel.to_parquet(OUT_PANEL, index=False)
        ev.to_parquet(OUT_EVENTS, index=False)
        print(f"→ {OUT_PANEL.relative_to(ROOT)}")
        print(f"→ {OUT_EVENTS.relative_to(ROOT)}")

    print("\n下修事件（按时间倒序抽查 12 个）:")
    print(ev.tail(12)[["name", "date", "conv_value_ret", "prem_drop", "cb_close"]].to_string(index=False))


if __name__ == "__main__":
    main()
