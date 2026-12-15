import sys, time
sys.path.insert(0, "backend")
from datetime import date
from pathlib import Path
from app.services import limit_state
from app.services.limit_state import get_limit_state, recompute_boards_range

data = Path("data")
limit_state.clear_cache()
t0 = time.perf_counter()
st = get_limit_state(data, date(2026, 12, 15))
print("state 12-15", round(time.perf_counter() - t0, 3), "s ready", st.ready,
      "max up", max(st.up.values() or [0]), "max down", max(st.down.values() or [0]),
      "603370", st.up.get("603370.SH"))
t0 = time.perf_counter()
st2 = get_limit_state(data, date(2026, 12, 15))
print("state 12-15 cached", round(time.perf_counter() - t0, 3), "s", st2 == st)
# 历史长连板日：2026-01-06/07 胜通能源 13/14 板
for ds, sym in [("2026-01-06", "001331.SZ"), ("2026-01-07", "001331.SZ"), ("2026-12-03", None)]:
    st = get_limit_state(data, date.fromisoformat(ds))
    if sym:
        print(ds, sym, "up", st.up.get(sym), "max", max(st.up.values() or [0]))
    else:
        print(ds, "max", max(st.up.values() or [0]), "000158", st.up.get("000158.SZ"))
# 区间
t0 = time.perf_counter()
r = recompute_boards_range(data, date(2025, 12, 1), date(2026, 1, 10))
print("range", r.height, "rows", round(time.perf_counter() - t0, 2), "s")
print(r.filter((r["symbol"] == "001331.SZ") & (r["date"] >= date(2026, 1, 5))).sort("date"))
