from pathlib import Path
from datetime import date
from app.services.limit_state import get_limit_state
st = get_limit_state(Path(r"D:\DSH\tick-stock-panel\data"), date(2026,12,15))
print("ready", st.ready, "as_of", st.as_of, "prev", st.prev_as_of, "n_up", len(st.up), "max_up", max(st.up.values()) if st.up else 0)
for s in ("603370.SH","600719.SH","002364.SZ"):
    print(s, st.up.get(s), st.prev_up.get(s))
print("limit_up_count", sum(1 for v in st.up.values() if v>0))
