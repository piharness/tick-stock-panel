"""当前环境画像 + 「做市商被迫接货」信号检验。

背景：国家队自 2024 起以宽基 ETF 为主要工具，身份从「提供资本的平准基金」
滑向「提供流动性的最后做市商」。若此判断成立，则个人唯一能占据的位置不是
「跟着它买方向」，而是「接它的溢出库存」。本脚本回答两件事：

  1) 当前是什么环境？—— 用「成交额」与「振幅」两条独立序列判断
     是「慢牛窄幅」还是「缩量高波」。这决定任何价差型策略是否还有空间。
  2) 「跌 + 放量 = 做市商被迫接货」这个代理是否可交易？—— 检验其后
     T+3 / T+5 的修复幅度与胜率，并按月分解看是否稳定。

口径（不许改，否则结论不可比）：
  - 成交额 = kline_daily_enriched 全市场 amount 日求和（元）；振幅 = (high-low)/raw_close。
  - 宽基六只：510300 510050 510500 159919 159915 588000。
  - 放量倍数分母 = 该标的过去 20 日均量（不含当日，避免前视）。
  - 前瞻收益：T+1 开盘买 → T+3 / T+5 收盘卖。ETF 无印花税，双边成本约 0.01%，未计滑点。
  - 窗口内当日文件（写盘中）必须排除，否则 parquet 读出来是半截。

已知边界：
  - n=74 事件但只有 ~40 个独立交易日（同日多只 ETF 同时触发），有效样本远小于 n。
  - 份额与 IOPV 本地缺失，做市商库存只能用「跌 + 放量」代理，无法直接观测。
  - 样本只有一个 regime（2025-11 ~ 2026-12），不可外推。

输出：data/.scratch/mm_liquidity.json
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "mm_liquidity.json"
TODAY = "2026-12-11"
WIDE = ("510300.SH", "510050.SH", "510500.SH", "159919.SZ", "159915.SZ", "588000.SH")


def _pq(pattern: str, exclude_today: bool = True) -> str:
    files = sorted(glob.glob(str(ROOT / pattern)))
    if exclude_today:
        files = [f for f in files if f"date={TODAY}" not in f]
    if not files:
        raise SystemExit(f"no parquet under {pattern}")
    lst = "[" + ",".join(repr(f.replace("\\", "/")) for f in files) + "]"
    return lst


def main() -> None:
    con = duckdb.connect()
    daily = _pq("data/kline_daily_enriched/date=*/part.parquet")
    etf = _pq("data/kline_etf_enriched/date=*/part.parquet")

    # 1) 环境画像：全市场成交额与振幅（按月）
    env = con.execute(
        f"""
        with x as (select date,(high-low)/nullif(raw_close,0)*100 amp, amount from read_parquet({daily}, union_by_name=true)),
        d as (select date, median(amp) amp, sum(amount) amt from x group by 1)
        select strftime(date,'%Y-%m') m, round(median(amp),2) amp_med, round(avg(amt)/1e8,0) amt_yi
        from d group by 1 order by 1
        """
    ).fetchall()

    # 2) 宽基 ETF 振幅（按月）：做市商若在磨平价差，这条应该下降
    etf_amp = con.execute(
        f"""
        with x as (select date,(high-low)/nullif(raw_close,0)*100 amp from read_parquet({etf}, union_by_name=true)
                   where symbol in {WIDE}),
        d as (select date, median(amp) amp from x group by 1)
        select strftime(date,'%Y-%m') m, round(median(amp),2) amp_med from d group by 1 order by 1
        """
    ).fetchall()

    # 3) 接货信号：跌>1% 且量>1.4×，看 T+3 / T+5 修复
    base = f"""
        with b as (
          select symbol,date,open,close,amount,
            close/lag(close) over (partition by symbol order by date)-1 ret,
            avg(amount) over (partition by symbol order by date rows between 20 preceding and 1 preceding) ma20,
            lead(open,1)  over (partition by symbol order by date) o1,
            lead(close,3) over (partition by symbol order by date) c3,
            lead(close,5) over (partition by symbol order by date) c5,
            lead(close,10) over (partition by symbol order by date) c10
          from read_parquet({etf}, union_by_name=true) where symbol in {WIDE}
        )
    """
    cond_a = "ret<=-0.01 and amount/ma20>=1.4"
    cond_b = "ret<=-0.01"
    cond_c = "ret>-0.01 and ret<=0.01"

    def summary(cond: str) -> list:
        return con.execute(
            base
            + f"""
            select count(*) n,
              round(100*avg(case when c3/o1>1 then 1 else 0 end),0) win3,
              round(100*median(c3/o1-1),2) m3,
              round(100*median(c5/o1-1),2) m5,
              round(100*median(c10/o1-1),2) m10
            from b where {cond} and o1 is not null and c10 is not null
            """
        ).fetchone()

    by_month = con.execute(
        base
        + f"""
        select strftime(date,'%Y-%m') m, count(distinct date) d,
          round(100*median(c3/o1-1),2) m3, round(100*median(c5/o1-1),2) m5
        from b where {cond_a} and o1 is not null group by 1 order by 1
        """
    ).fetchall()

    indep = con.execute(
        base
        + f"select count(*) n, count(distinct date) d from b where {cond_a} and o1 is not null"
    ).fetchone()

    result = {
        "window": {"env_rows": len(env), "env_first": env[0][0], "env_last": env[-1][0]},
        "env_monthly": [{"m": m, "amp_med": a, "amt_yi": t} for m, a, t in env],
        "etf_amp_monthly": [{"m": m, "amp_med": a} for m, a in etf_amp],
        "signal_A_drop_vol": dict(zip(("n", "win3", "m3", "m5", "m10"), summary(cond_a))),
        "signal_B_drop_only": dict(zip(("n", "win3", "m3", "m5", "m10"), summary(cond_b))),
        "baseline_flat": dict(zip(("n", "win3", "m3", "m5", "m10"), summary(cond_c))),
        "signal_A_independent_days": indep[1],
        "signal_A_by_month": [{"m": m, "days": d, "m3": a, "m5": b} for m, d, a, b in by_month],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print("环境（全市场，月中位振幅 / 日均成交额亿）")
    for m, a, t in env[-14:]:
        print(f"  {m}  amp {a:5.2f}%  amt {t:8.0f}")
    print("宽基 ETF 月中位振幅")
    for m, a in etf_amp[-14:]:
        print(f"  {m}  {a:5.2f}%")
    print(f"信号A 跌>1%且量>1.4x: {result['signal_A_drop_vol']}  独立日 {indep[1]}")
    print(f"信号B 仅跌>1%       : {result['signal_B_drop_only']}")
    print(f"基准  平盘           : {result['baseline_flat']}")
    print(f"-> {OUT}")


if __name__ == "__main__":
    sys.exit(main())
