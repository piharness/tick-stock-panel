"""抓上交所期权风险指标（含隐含波动率），落成月度期权链面板。

为什么是月度而不是逐日：本仓要回答的是「按 IV 卖/买一个月期权赚不赚」，
观察单位是「标的-月」，所以只需要每月建仓日的期权链。逐日抓 2600 天没有增量信息，
只会把接口打爆（每请求约 1.5s）。

口径：
- 建仓日 = 每月**第一个交易日**（取自 ETF 日线日历），到期 = 该月**第四个星期三**。
- 合约交易代码解析：`510050C2612A02650` → 标的 510050 / C / 2612 / A / 行权价 2.650。
- 只保留 `隐含波动率 > 0` 的合约（深度实值那条腿 IV 无定义，交易所给 0）。

产出：`data/option_iv/chain.parquet`（date, code, underlying, cp, yymm, strike, iv, name）
缓存：`data/option_iv/raw/date=YYYYMMDD.parquet`，重复运行不会重复请求。

用法：
    backend/.venv/Scripts/python.exe analysis/_fetch_option_iv.py --take 3
    backend/.venv/Scripts/python.exe analysis/_fetch_option_iv.py
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
VENDOR = Path("D:/DSH/_vendor_ak")          # akshare 装在仓库外，避免污染项目环境
BACKFILL = ROOT / "data/backfill_20261204/etf_daily_full.parquet"
PART_DIR = ROOT / "data/kline_etf_daily"
OUT_DIR = ROOT / "data/option_iv"
RAW_DIR = OUT_DIR / "raw"
CHAIN = OUT_DIR / "chain.parquet"

CODE_RE = re.compile(r"^(\d{6})([CP])(\d{4})([A-Z]?)(\d{5})$")


def _ensure_ak():
    if str(VENDOR) not in sys.path:
        sys.path.append(str(VENDOR))
    import akshare as ak
    return ak


OPT_START = "20150209"      # 上交所 ETF 期权首日；之前抓也白抓（akshare 内部会 KeyError）


def calendar() -> pd.Series:
    """交易日历：backfill + 比它新的日分区（分区名就是交易日）。"""
    d = pd.read_parquet(BACKFILL, columns=["date"])
    d["date"] = pd.to_datetime(d["date"])
    days = set(d["date"].unique())
    if PART_DIR.exists():
        for p in PART_DIR.glob("date=*"):
            try:
                days.add(pd.Timestamp(p.name[5:]))
            except ValueError:
                continue
    cal = pd.Series(sorted(days))
    return cal[cal >= pd.Timestamp("2015-02-09")]


def monthly_dates() -> list[str]:
    """每月第一个交易日 —— **分位与路径统计的唯一基准**（口径固定，不随增量漂移）。"""
    cal = calendar()
    g = cal.groupby([cal.dt.year, cal.dt.month]).first()
    return [t.strftime("%Y%m%d") for t in g]


def recent_dates(n: int) -> list[str]:
    """最近 n 个交易日 —— 只用来补「当前」，不进分位。"""
    cal = calendar()
    return [t.strftime("%Y%m%d") for t in cal.iloc[-n:]]


def parse(df: pd.DataFrame, dt: str) -> pd.DataFrame:
    x = df.rename(columns={"合约交易代码": "code", "隐含波动率": "iv", "合约简称": "name"}).copy()
    x["date"] = pd.to_datetime(dt)
    x["iv"] = pd.to_numeric(x["iv"], errors="coerce")
    x = x[x["iv"] > 0]
    m = x["code"].str.extract(CODE_RE)
    x["underlying"] = m[0]
    x["cp"] = m[1]
    x["yymm"] = m[2]
    x["strike"] = pd.to_numeric(m[4], errors="coerce") / 1000.0
    x = x.dropna(subset=["underlying", "cp", "strike", "iv"])
    # 行权价小数位：510050 是 3 位（2.650），510300/588000 也是 3 位（4.000 / 1.000）
    return x[["date", "code", "underlying", "cp", "yymm", "strike", "iv", "name"]]


def fetch(dates: list[str], sleep: float) -> None:
    ak = _ensure_ak()
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    ok = skip = bad = 0
    for i, dt in enumerate(dates, 1):
        p = RAW_DIR / f"date={dt}.parquet"
        if p.exists():
            skip += 1
            continue
        try:
            df = ak.option_risk_indicator_sse(date=dt)
            if df is None or df.empty or "合约交易代码" not in df.columns:
                bad += 1
                print(f"[{i}/{len(dates)}] {dt} 空")
                continue
            parse(df, dt).to_parquet(p, index=False)
            ok += 1
            print(f"[{i}/{len(dates)}] {dt} {len(df)} 行")
        except Exception as e:                                    # noqa: BLE001
            bad += 1
            print(f"[{i}/{len(dates)}] {dt} ERR {type(e).__name__}: {str(e)[:80]}")
        time.sleep(sleep)
    print(f"\n抓取完成：新增 {ok} / 跳过 {skip} / 失败 {bad}")


def rebuild() -> None:
    parts = sorted(RAW_DIR.glob("date=*.parquet"))
    if not parts:
        raise SystemExit("没有任何缓存分区")
    chain = pd.concat([pd.read_parquet(p) for p in parts], ignore_index=True)
    chain = chain.drop_duplicates(["date", "code"]).sort_values(["date", "underlying", "cp", "strike"])
    chain.to_parquet(CHAIN, index=False)
    print(f"面板：{len(chain):,} 行 / {chain['date'].nunique()} 天 / "
          f"{chain['date'].min().date()}..{chain['date'].max().date()} / "
          f"{chain['underlying'].nunique()} 个标的")
    print("标的：", sorted(chain["underlying"].unique()))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--take", type=int, default=0, help="只抓前 N 个日期（调试用）")
    ap.add_argument("--sleep", type=float, default=0.6)
    ap.add_argument("--daily", type=int, default=0,
                    help="逐日增量：只补最近 N 个交易日（已缓存自动跳过）")
    ap.add_argument("--rebuild-only", action="store_true", help="只用缓存重建 chain.parquet")
    args = ap.parse_args()

    if args.rebuild_only:
        dates = []
    elif args.daily:
        dates = recent_dates(args.daily)
    else:
        dates = monthly_dates()
    if args.take:
        dates = dates[: args.take]
    if dates:
        print(f"日期数 {len(dates)}：{dates[0]} .. {dates[-1]}")
        fetch(dates, args.sleep)
    rebuild()          # 无论抓没抓，都从缓存重建面板 —— 否则抓到了也不生效


if __name__ == "__main__":
    main()
