import json, pathlib, re
p = pathlib.Path(r"D:\DSH\tick-stock-panel\.tmp\audit-20261215\live_verify.jsonl")
rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
def has(t, s): return "Y" if s in t else "N"
for r in rows:
    t = r.get("text","")
    route = r["route"]
    if route == "/":
        i = t.find("最高连板")
        print("[/] 情绪评分", has(t,"情绪评分"), "口径说明", has(t,"口径说明"), "不可互替", has(t,"不可互相替代"), "最高连板", has(t,"最高连板"), "3板", has(t,"3板"), "华新精科", has(t,"华新精科"))
        if i>=0: print("  snip:", t[i:i+90].replace("\n"," | "))
    elif route == "/regime":
        i = t.find("状态转换")
        print("[/regime] 口径说明", has(t,"口径说明"), "最新环境状态", has(t,"最新环境状态"), "5331", has(t,"5331"), "状态分布", has(t,"状态分布"), "clickedAll", r.get("clickedAll"))
        if i>=0: print("  snip:", t[i:i+120].replace("\n"," | "))
    elif route == "/playbook":
        print("[/playbook] 极弱负相关", has(t,"极弱负相关"), "±0.07", has(t,"±0.07"), "旧百分比", has(t,"−2.5% 对次日收益"))
    elif route == "/review":
        i = t.find("龙虎榜"); j = t.find("净买 Top5")
        print("[/review] 去重", has(t,"去重"), "1日榜", has(t,"1日榜"), "华胜天成次数", t.count("华胜天成"))
        if j>=0: print("  top5 snip:", t[j:j+260].replace("\n"," | "))
    elif route == "/etf-signals":
        print("[/etf-signals] #12", has(t,"#12"), "#20", has(t,"#20"))
    elif route == "/indices":
        print("[/indices] +0.21%", has(t,"+0.21%"), " 0.21%", has(t," 0.21%"), "len", r.get("len"))
    elif route == "/lifecycle":
        print("[/lifecycle] clickedExec", r.get("clickedExec"), "全部", has(t,"全部"), "只看份额为正", has(t,"只看份额为正"), "份额为正优先", has(t,"份额为正优先"), "len", r.get("len"))
    elif route == "/etf-intraday":
        i = t.find("候选与市场")
        print("[/etf-intraday] 今天不下单", has(t,"今天不下单"), "6 个可下注", has(t,"6 个可下注"), "0 个可下注", has(t,"0 个可下注"))
        if i>=0: print("  snip:", t[i:i+150].replace("\n"," | "))
    elif route == "/screener":
        print("[/screener] len", r.get("len"), "策略", has(t,"策略"))
        print("  text:", t[250:420].replace("\n"," | "))
    elif route == "/ai-qa":
        print("[/ai-qa] len", r.get("len"))
        print("  text:", t[250:420].replace("\n"," | "))
    elif route == "/stock-analysis":
        print("[/stock-analysis] len", r.get("len"))
