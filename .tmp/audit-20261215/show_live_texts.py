import json, pathlib
rows = [json.loads(l) for l in pathlib.Path(r"D:\DSH\tick-stock-panel\.tmp\audit-20261215\live_verify.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
for r in rows:
    if r["route"] in ("/indices","/screener","/ai-qa","/stock-analysis"):
        print("="*20, r["route"], r.get("len"))
        print(r.get("text","")[:1200])
