"""93 只「页面内且带拆分」的 ETF：不复权 vs 复权，状态与回撤差多少。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.services.market_lifecycle import DEFAULT_THRESHOLD, Lifecycle  # noqa: E402

DAILY = Path("data/etf_lifecycle/daily.parquet")
LATEST = Path("data/etf_lifecycle/latest.json")


def find_splits(frame: pl.DataFrame) -> list[tuple[str, int]]:
    pdf = frame.select(["date", "open", "close"]).to_pandas()
    pdf["pc"] = pdf["close"].shift(1)
    pdf["gap"] = pdf["open"] / pdf["pc"] - 1
    out = []
    for _, r in pdf[pdf["gap"] < -0.30].iterrows():
        ratio = round(r["pc"] / r["open"])
        if 2 <= ratio <= 5:
            out.append((str(r["date"]), int(ratio)))
    return out


def adjust(frame: pl.DataFrame, splits: list[tuple[str, int]]) -> pl.DataFrame:
    out = frame
    for date, ratio in splits:
        out = out.with_columns(
            [pl.when(pl.col("date") < date).then(pl.col(c) / ratio).otherwise(pl.col(c)).alias(c)
             for c in ("open", "high", "low", "close")]
            + [pl.when(pl.col("date") < date).then(pl.col("volume") * ratio)
               .otherwise(pl.col("volume")).alias("volume")])
    return out


def snap(frame: pl.DataFrame) -> dict:
    lc = Lifecycle("X", frame.select(["date", "close", "volume"]),
                   DEFAULT_THRESHOLD, with_stats=False)
    st = lc.state
    now = float(lc.close[-1])
    return {
        "state": st.state,
        "dd": now / st.run_high - 1 if st.run_high else None,
        "dl": now / st.run_low - 1 if st.run_low else None,
        "npiv": len(lc.pivots),
        "worst": min([c.dn.ret for c in lc.cycles if c.dn and c.dn.ret is not None], default=None),
    }


def main() -> None:
    d = pl.read_parquet(DAILY).with_columns(pl.col("date").cast(pl.Utf8)).sort(["symbol", "date"])
    computed = {x["symbol"]: x.get("name", "") for x in
                json.loads(LATEST.read_text(encoding="utf-8")).get("items", [])}

    diff_state, dd_big, rows = 0, 0, []
    for sym in computed:
        raw = d.filter(pl.col("symbol") == sym)
        if raw.height < 500:
            continue
        sp = find_splits(raw)
        if not sp:
            continue
        adj = adjust(raw, sp)
        a, b = snap(raw), snap(adj)
        d_dd = (a["dd"] or 0) - (b["dd"] or 0)
        state_diff = a["state"] != b["state"]
        diff_state += state_diff
        if abs(d_dd) > 0.10:
            dd_big += 1
        rows.append((sym, computed[sym], sp[-1][0], sp[-1][1], a["state"], b["state"],
                     a["dd"], b["dd"], d_dd, a["npiv"], b["npiv"]))

    rows.sort(key=lambda r: r[8])
    print(f"带拆分且在页面内：{len(rows)} 只 | 状态不同：{diff_state} 只 | "
          f"回撤差 >10pp：{dd_big} 只\n")
    print(f"{'symbol':<11}{'name':<18}{'拆分':<12}{'态(原/复权)':<20}{'回撤原':>9}{'回撤复权':>10}{'差':>8}{'piv':>9}")
    for r in rows:
        nm = (r[1] or "")[:8]
        pad = " " * max(0, 18 - len(nm) * 2)
        print(f"{r[0]:<11}{nm}{pad}{r[2]}×{r[3]:<2}{r[4][:6]+'/'+r[5][:6]:<20}"
              f"{r[6]:>8.1%}{r[7]:>9.1%}{r[8]:>+8.1%}{r[9]:>5}/{r[10]:<4}")


if __name__ == "__main__":
    main()
