"""抓取行业 ETF 的不复权日线长历史（腾讯 ifzq），落到 data/.scratch/etf_band/。

为什么不用 akshare：东方财富 push2 已对本机 IP 限流，且反复重试会延长封禁。

为什么必须「不复权」：本项目研究的是「价格是不是围着某个数字区间动」，
复权价是今天的价格坐标系倒推出来的数字，历史价位的绝对值被改写，
任何「整数关口 / 数字区间」检验都会失去意义。

样本范围：本地近一年 ETF 日线（data/kline_etf_daily）上做流动性排序，
用 analysis/_diag_industry_etf_asym.classify 归类，每个行业取成交额前 5 只；
另加 4 只宽基做对照（不参与行业统计，只用来观察「行业 vs 宽基」是否有别）。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pandas as pd
import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / ".scratch" / "etf_band"
RAW = OUT / "raw"

sys.path.insert(0, str(ROOT))
from analysis._diag_industry_etf_asym import classify  # noqa: E402

WINDOWS = [
    ("2012-01-01", "2013-12-31"),
    ("2014-01-01", "2015-12-31"),
    ("2016-01-01", "2017-12-31"),
    ("2018-01-01", "2019-12-31"),
    ("2020-01-01", "2021-12-31"),
    ("2022-01-01", "2023-12-31"),
    ("2024-01-01", "2025-12-31"),
    ("2026-01-01", "2026-12-08"),
]

CONTROL = ["510300.SH", "510500.SH", "159915.SZ", "588000.SH"]
TOP_PER_IND = 5


def tq(sym: str) -> str:
    code, mkt = sym.split(".")
    return ("sh" if mkt == "SH" else "sz" if mkt == "SZ" else "bj") + code


def build_universe() -> dict[str, str]:
    import glob

    fs = sorted(glob.glob(str(ROOT / "data" / "kline_daily_enriched" / "date=*" / "part.parquet")))
    # 本地 ETF 日线在 kline_etf_enriched
    fs = sorted(glob.glob(str(ROOT / "data" / "kline_etf_enriched" / "date=*" / "part.parquet")))[-60:]
    d = pd.concat([pd.read_parquet(f, columns=["symbol", "date", "close", "amount"]) for f in fs])
    names = pd.read_parquet(ROOT / "data" / "instruments_etf" / "instruments_etf.parquet")
    names = names.set_index("symbol")["name"].to_dict()
    d["ind"] = [classify(names.get(s, ""), s) for s in d.symbol]
    d = d[d.ind.notna()]
    liq = d.groupby("symbol").amount.median().sort_values(ascending=False)
    liq = liq[liq >= 2e7]
    rows = d[["symbol", "ind"]].drop_duplicates()
    rows["amt"] = rows.symbol.map(liq)
    rows = rows[rows.amt.notna()]
    uni = (
        rows.sort_values(["ind", "amt"], ascending=[True, False])
        .groupby("ind")
        .head(TOP_PER_IND)
    )
    out = {r.symbol: f"{r.ind}:{names.get(r.symbol,'')}" for r in uni.itertuples()}
    for c in CONTROL:
        out.setdefault(c, f"宽基:{names.get(c,'')}")
    return out


def fetch_one(sym: str, sess: httpx.Client) -> pd.DataFrame:
    frames = []
    for a, b in WINDOWS:
        url = (
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
            f"?param={tq(sym)},day,{a},{b},640,"
        )
        for attempt in range(2):
            try:
                js = sess.get(url).json()
                node = js.get("data", {}).get(tq(sym), {})
                arr = node.get("day") or []
                if arr:
                    frames.append(
                        pd.DataFrame(
                            [(x[0], float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[5])) for x in arr],
                            columns=["date", "open", "close", "high", "low", "volume"],
                        )
                    )
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 1:
                    print(f"  ! {sym} {a} {type(e).__name__}", flush=True)
                time.sleep(1.0)
        time.sleep(0.05)
    if not frames:
        return pd.DataFrame()
    d = pd.concat(frames).drop_duplicates("date").sort_values("date")
    d["symbol"] = sym
    return d


def main() -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    uni = build_universe()
    meta = OUT / "universe.json"
    meta.write_text(json.dumps(uni, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"universe {len(uni)} symbols", flush=True)
    sess = httpx.Client(
        timeout=20.0,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"},
    )
    rows = []
    for i, (sym, lab) in enumerate(uni.items(), 1):
        d = fetch_one(sym, sess)
        if d.empty:
            print(f"[{i}/{len(uni)}] {sym} {lab} EMPTY", flush=True)
            continue
        d.to_parquet(RAW / f"{sym}.parquet", index=False)
        print(f"[{i}/{len(uni)}] {sym} {lab} {len(d)} rows {d.date.iloc[0]}→{d.date.iloc[-1]}", flush=True)
        rows.append({"symbol": sym, "label": lab, "n": len(d), "start": d.date.iloc[0], "end": d.date.iloc[-1]})
    pd.DataFrame(rows).to_csv(OUT / "coverage.csv", index=False)
    print("done", len(rows))


if __name__ == "__main__":
    main()
