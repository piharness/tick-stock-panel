import json, pathlib
rows = [json.loads(l) for l in pathlib.Path(r"D:\DSH\tick-stock-panel\.tmp\audit-20261215\live_verify2.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
for r in rows:
    t = r.get("text","")
    if r["route"] == "/etf-intraday":
        i = t.find("候选与市场")
        print("[/etf-intraday]", t[i:i+170].replace("\n"," | ") if i>=0 else "NO BLOCK")
        print("  今天不下单:", "今天不下单" in t, "| 6 个可下注:", "6\n个可下注" in t or "6 个可下注" in t)
    else:
        print("[/indices] len", r.get("len"), "加载中:", "加载中" in t, "失败:", "失败" in t)
        print("  text tail:", t[-500:].replace("\n"," | "))
