import json
import sys
from pathlib import Path

import polars as pl

sys.path.insert(0, "backend")
from app.services.market_lifecycle import Lifecycle

df = pl.read_parquet(".tmp/600571_adj.parquet")
lc = Lifecycle("600571.SH", df, 0.25)

pos = lc.position
out = {
    "state": pos.state,
    "since": str(pos.since),
    "cycle_no": pos.cycle_no,
    "low": {"date": str(pos.cycle.up.start.date), "px": pos.cycle.up.start.price},
    "high": {"date": str(pos.cycle.up.end.date) if pos.cycle.up.end else None,
             "px": pos.cycle.up.end.price if pos.cycle.up.end else None},
    "now": pos.now_px if hasattr(pos, "now_px") else None,
    "month_in_cycle": pos.month_in_cycle,
    "gain_from_low": pos.gain_from_low,
    "drawdown": pos.drawdown,
    "max_gain": pos.max_gain,
    "up_months": pos.cycle.up.months,
    "up_ret": pos.cycle.up.ret,
    "up_speed": pos.cycle.up.speed,
    "up_max_dd": pos.up_max_dd,
    "up_retest_gap": getattr(pos, "up_retest_gap", None),
    "vol_vs_base": pos.vol_vs_base,
    "state_obj": str(getattr(lc, "_state", None)),
}
st = lc.state if hasattr(lc, "state") else None
payload = lc.payload() if hasattr(lc, "payload") else None
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
if payload:
    print("---state---")
    print(json.dumps(payload.get("state"), ensure_ascii=False, default=str))
    print("---state_stats---")
    print(json.dumps(payload.get("state_stats"), ensure_ascii=False, default=str)[:3000])
    print("---scenarios---")
    print(json.dumps(payload.get("scenarios"), ensure_ascii=False, default=str))
    print("---position---")
    print(json.dumps(payload.get("position"), ensure_ascii=False, default=str)[:2000])
    print("---cycles tail---")
    print(json.dumps((payload.get("cycles") or [])[-3:], ensure_ascii=False, default=str)[:2000])
