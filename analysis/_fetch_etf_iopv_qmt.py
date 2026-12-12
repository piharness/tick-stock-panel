"""QMT IOPV 历史下载（etfiopv1m）。

前提：XtMiniQmt.exe 已启动并登录，58610 端口在监听。

用法：
    python analysis/_fetch_etf_iopv_qmt.py --probe
    python analysis/_fetch_etf_iopv_qmt.py --top 120

输出：
    data/etf_iopv/qmt/probe.json          历史深度探查结果
    data/etf_iopv/qmt/iopv_1m.parquet     合并后的分钟 IOPV
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "etf_iopv" / "qmt"
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT / "data" / "_probe_t0" / "_extlib"))
from xtquant import xtdata  # noqa: E402


def probe(sym: str = "510300.SH") -> dict:
    print(f"probe {sym} ...", flush=True)
    for period in ("etfiopv1m", "etfiopv1d"):
        try:
            xtdata.download_history_data(sym, period=period)
        except Exception as e:  # noqa: BLE001
            print(f"  download {period} err: {e}", flush=True)
    res = {}
    for period in ("etfiopv1m", "etfiopv1d"):
        try:
            d = xtdata.get_market_data_ex([], [sym], period=period)
            df = d.get(sym) if isinstance(d, dict) else None
            if df is None or len(df) == 0:
                res[period] = {"rows": 0}
                continue
            idx = list(df.index)
            res[period] = {
                "rows": int(len(df)),
                "cols": list(df.columns),
                "start": str(idx[0]),
                "end": str(idx[-1]),
                "head": df.head(2).to_dict("records"),
            }
            print(f"  {period}: {len(df)} 行, {idx[0]} ~ {idx[-1]}, 字段 {list(df.columns)}", flush=True)
        except Exception as e:  # noqa: BLE001
            res[period] = {"error": str(e)}
            print(f"  {period} err: {e}", flush=True)
    (OUT / "probe.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--top", type=int, default=0, help="按成交额取前 N 只 ETF")
    args = ap.parse_args()

    if args.probe:
        probe()
        return

    if not args.top:
        print("需要 --probe 或 --top N")
        return

    # 用东财成交额排名确定标的池
    import urllib.request

    base = "https://push2.eastmoney.com/api/qt/clist/get"
    codes = []
    for pn in range(1, args.top // 100 + 2):
        url = (f"{base}?pn={pn}&pz=100&po=1&np=1&ut=bd1d9ddb04089700cf9c27f6f7426281"
               f"&fltt=2&invt=2&fid=f6&fs=b:MK0021,b:MK0022,b:MK0023,b:MK0024&fields=f12,f13,f14")
        obj = json.loads(urllib.request.urlopen(
            urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                                 "Referer": "https://quote.eastmoney.com/"}),
            timeout=10).read())
        for d in obj["data"]["diff"]:
            mk = "SH" if d["f13"] == 1 else "SZ"
            codes.append(f"{d['f12']}.{mk}")
        if len(codes) >= args.top:
            break
        time.sleep(0.3)
    codes = codes[: args.top]
    print(f"{len(codes)} 只", flush=True)

    for i, c in enumerate(codes):
        try:
            xtdata.download_history_data(c, period="etfiopv1m")
        except Exception as e:  # noqa: BLE001
            print(f"  {c} err {e}", flush=True)
        if i % 20 == 0:
            print(f"  {i}/{len(codes)}", flush=True)

    rows = []
    for i, c in enumerate(codes):
        try:
            d = xtdata.get_market_data_ex([], [c], period="etfiopv1m")
            df = d.get(c) if isinstance(d, dict) else None
            if df is None or len(df) == 0:
                continue
            df = df.reset_index()
            first = df.columns[0]
            df = df.rename({first: "datetime"})
            df.insert(0, "symbol", c)
            rows.append(pl.from_pandas(df))
        except Exception as e:  # noqa: BLE001
            print(f"  pull {c} err {e}", flush=True)
        if i % 20 == 0:
            print(f"  pull {i}/{len(codes)}", flush=True)

    if rows:
        all_df = pl.concat(rows, how="diagonal_relaxed")
        path = OUT / "iopv_1m.parquet"
        all_df.write_parquet(path)
        print(f"wrote {path} rows={all_df.height} cols={all_df.columns}", flush=True)
    else:
        print("没有取到数据", flush=True)


if __name__ == "__main__":
    main()
