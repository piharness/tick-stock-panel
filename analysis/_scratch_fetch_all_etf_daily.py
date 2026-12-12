"""批量拉取全部股票型 ETF 的 sina 日K（长历史），写合并 parquet。

分类：instruments_etf.asset_type 全是 etf，按名称剔除债/商品/货币/跨境，余下视为股票型。
sina 接口无鉴权，6 并发实测稳定；失败重试 2 次。
"""
from __future__ import annotations

import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, "D:/DSH/_vendor_ak")

import akshare as ak  # noqa: E402
import polars as pl  # noqa: E402

OUT = Path("data/.scratch/etf_tp/all_daily.parquet")
LOG = Path("data/.scratch/etf_tp/all_daily.log")


def classify() -> pl.DataFrame:
    df = pl.read_parquet("data/instruments_etf/instruments_etf.parquet")
    n = pl.col("name")
    cls = (
        pl.when(n.str.contains("债|国开|政金|短融|信用|转债|7-10年|地方债")).then(pl.lit("bond"))
        .when(n.str.contains("黄金|白银|豆粕|原油|能源化工|有色期货")).then(pl.lit("commodity"))
        .when(n.str.contains("货币")).then(pl.lit("money"))
        .when(n.str.contains("港|恒生|H股|纳指|纳斯达克|标普|日经|德国|法国|中概|海外|亚太|MSCI|美国|东南亚|沙特|越南|全球"))
        .then(pl.lit("cross"))
        .otherwise(pl.lit("stock"))
        .alias("cls")
    )
    return df.with_columns(cls)


def sina_code(sym: str) -> str:
    code, mkt = sym.split(".")
    return ("sh" if mkt == "SH" else "sz") + code


def fetch(sym: str) -> pl.DataFrame | None:
    for _ in range(2):
        try:
            d = ak.fund_etf_hist_sina(symbol=sina_code(sym))
            if d is None or len(d) < 60:
                raise RuntimeError("too short")
            return pl.from_pandas(d).with_columns(
                pl.lit(sym).alias("symbol"), pl.col("date").cast(pl.Utf8).str.slice(0, 10)
            ).select(["symbol", "date", "open", "high", "low", "close", "volume"])
        except Exception:  # noqa: BLE001
            time.sleep(0.6)
    return None


def main() -> None:
    cls = classify()
    syms = cls.filter(pl.col("cls") == "stock")["symbol"].to_list()
    print(f"股票型 {len(syms)} 只，开始拉取", flush=True)

    frames, fails = [], []
    done = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch, s): s for s in syms}
        for f in as_completed(futs):
            s = futs[f]
            try:
                r = f.result()
            except Exception:  # noqa: BLE001
                r = None
            if r is None:
                fails.append(s)
            else:
                frames.append(r)
            done += 1
            if done % 100 == 0:
                print(f"  {done}/{len(syms)} ok={len(frames)} fail={len(fails)} "
                      f"{time.time()-t0:.0f}s", flush=True)

    if frames:
        allx = pl.concat(frames, how="vertical")
        allx.write_parquet(OUT)
        print(f"写入 {OUT} rows={allx.height} symbols={allx['symbol'].n_unique()}", flush=True)
    LOG.write_text("fails:\n" + "\n".join(fails), encoding="utf-8")
    print(f"失败 {len(fails)} 只，见 {LOG}", flush=True)


if __name__ == "__main__":
    main()
