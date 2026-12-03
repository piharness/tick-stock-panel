"""行业级分辨率：20 个行业指数「跌下去能不能回来」的画像。

## 为什么不用 ETF 而用指数
ETF 池只有当前在市的 715 只，行业分布极不均（地产 16 只、煤炭钢铁 2 只），
且已清盘的样本缺失 —— 拿它做行业级结论会被幸存者偏差和小样本同时污染。
行业指数（`index_daily_full`，1996-2026）没有清盘、没有分红、每行业一条，
单位干净：**行业×时间**，不是「ETF×日」。

## 三个画像指标
1. **历史最高点之后的修复**：从历史最高到当前的跌幅、是否创过新高、用了多久。
   这一条直接区分「周期性」（跌下去还会回来）与「结构性」（再也回不去）。
2. **每次 dd52 ≤ −35% 之后的 200 日**：不是平均，而是逐次列出 —— 行业级的事件
   只有 3–6 次，平均会把「2015 崩了但 2019 回来」和「2021 崩了再没回来」抹平。
3. **最差的一次**：该行业历史上最惨的一次 200 日收益，作为尾部风险。

## 输出
analysis/_diag_industry_recovery_result.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
OUT = Path(__file__).resolve().parent / "_diag_industry_recovery_result.json"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _diag_intraday_timing_etf import INDUSTRY  # noqa: E402

# 手工指定代表指数：优先「名称最纯 + 历史最长」，避免 classify 选到「能源金属」当有色。
REP = {
    "地产基建": ("000006.SH", "地产指数"),
    "有色": ("000819.SH", "有色金属"),
    "煤炭钢铁": ("399990.SZ", "煤炭等权"),
    "银行": ("000134.SH", "上证银行"),
    "券商": ("399975.SZ", "证券公司"),
    "医药": ("000808.SH", "医药生物"),
    "电子": ("399811.SZ", "CSSW电子"),
    "计算机": ("399363.SZ", "国证计算机"),
    "通信": ("399389.SZ", "国证通信"),
    "传媒": ("399810.SZ", "CSSW传媒"),
    "军工": ("399368.SZ", "国证军工"),
    "电新": ("399417.SZ", "新能源车"),
    "汽车": ("399432.SZ", "智能汽车"),
    "消费": ("000069.SH", "消费80"),
    "农业": ("000949.SH", "中证农业"),
    "化工": ("000033.SH", "上证材料"),
    "公用环保": ("000007.SH", "公用指数"),
    "交运": ("399353.SZ", "国证物流"),
    "机械": ("000812.SH", "细分机械"),
    "石油": ("000908.SH", "300能源"),
}


def main() -> None:
    d = (pl.read_parquet(DATA / "backfill_20261117" / "index_daily_full.parquet")
         .filter(pl.col("close") > 0).sort(["symbol", "date"]))
    have = set(d["symbol"].unique().to_list())
    rows = []
    for ind, (sym, name) in REP.items():
        if sym not in have:
            print(f"  [skip] {ind} {sym} 不在 index_daily_full")
            continue
        g = d.filter(pl.col("symbol") == sym).sort("date")
        c = g["close"].to_numpy()
        dates = g["date"].to_numpy()
        n = len(c)
        if n < 300:
            continue

        peak_i = int(np.argmax(c))
        peak = float(c[peak_i])
        last = float(c[-1])
        dd_now = last / peak - 1

        # 是否在最高点之后再创新高
        made_new_high = bool(np.max(c[peak_i + 1:]) > peak) if peak_i < n - 1 else False
        if made_new_high:
            j = peak_i + 1 + int(np.argmax(c[peak_i + 1:] > peak))
            days_to_high = int(j - peak_i)
        else:
            days_to_high = None

        # 每次 dd52 ≤ −35% 之后 200 日的收益（逐次列出）
        dd52 = c / pl.Series(c).rolling_max(252).to_numpy() - 1
        ret1 = np.concatenate([[np.nan], c[1:] / c[:-1] - 1])
        vol20 = pl.Series(ret1).rolling_std(20).to_numpy() * np.sqrt(252)
        vol_q66 = pl.Series(vol20).rolling_quantile(0.66, "linear", window_size=500).to_numpy()
        trig = dd52 <= -0.35
        # 冷却 120 日：否则在 −35% 附近震荡的指数会把同一轮下跌切成十几次
        # （传媒 52 次、煤炭 42 次就是这么来的），N 被虚增，胜率失真。
        eps = []
        last_i = -10**9
        for i in range(1, n):
            if trig[i] and (i == 0 or not trig[i - 1]) and (i - last_i) >= 120:
                j = min(i + 200, n - 1)
                eps.append(dict(date=str(dates[i])[:10],
                                r200=round(float(c[j] / c[i] - 1) * 100, 1),
                                mae=round(float(np.min(c[i + 1:j + 1]) / c[i] - 1) * 100, 1)
                                if j > i else None,
                                f2=bool(vol_q66[i] == vol_q66[i] and vol20[i] > vol_q66[i])))
                last_i = i
        if not eps:
            continue
        r200 = [e["r200"] for e in eps]
        f2eps = [e["r200"] for e in eps if e["f2"]]
        rows.append(dict(
            industry=ind, symbol=sym, name=name, bars=n,
            f2_n=len(f2eps),
            f2_win=round(float(np.mean([x > 0 for x in f2eps])) * 100, 1) if f2eps else None,
            f2_med=round(float(np.median(f2eps)), 1) if f2eps else None,
            f2_worst=round(float(min(f2eps)), 1) if f2eps else None,
            start=str(dates[0])[:10], end=str(dates[-1])[:10],
            peak_date=str(dates[peak_i])[:10], peak=round(peak, 2),
            last=round(last, 2), dd_from_peak=round(dd_now * 100, 1),
            made_new_high=made_new_high, days_to_new_high=days_to_high,
            n_events=len(eps), eps=eps,
            win=round(float(np.mean([x > 0 for x in r200])) * 100, 1),
            med=round(float(np.median(r200)), 1),
            worst=round(float(min(r200)), 1),
            best=round(float(max(r200)), 1),
        ))

    rows.sort(key=lambda r: (-(r["dd_from_peak"]), r["med"]))
    res = dict(meta=dict(n_industries=len(rows),
                         note="指数为单位，无清盘偏差；事件数=行业独立下跌周期数，不是标的本数"),
               industries=rows)
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=float), encoding="utf-8")

    print(f"\n{'行业':<10}{'距历史高点':>10}{'创新高':>7}{'事件':>5}{'200日胜率':>10}{'中位':>8}{'最差':>8}")
    for r in rows:
        print(f'{r["industry"]:<10}{r["dd_from_peak"]:>9.1f}%{"是" if r["made_new_high"] else "否":>7}'
              f'{r["n_events"]:>5}{r["win"]:>9.0f}%{r["med"]:>7.1f}%{r["worst"]:>7.1f}%')
    print("\nwrote", OUT)


if __name__ == "__main__":
    main()
