"""生成 /etf-lifecycle 折叠视图的静态样张（真数据，可直接比对页面）。

输入：data/etf_lifecycle/groups.json（本仓 analysis/etf_lifecycle_groups.py 产出）
      data/etf_lifecycle/latest.json（取每只 ETF 的五态标签）
输出：docs/etf-lifecycle-fold-20261213.html
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
G = json.loads((ROOT / "data" / "etf_lifecycle" / "groups.json").read_text(encoding="utf-8"))
L = json.loads((ROOT / "data" / "etf_lifecycle" / "latest.json").read_text(encoding="utf-8"))

state_of = {it["symbol"]: it.get("state_label") for it in L.get("items", [])}

rows = []
for g in G["groups"][:14]:
    members = []
    for m in g["members"]:
        members.append({
            "symbol": m["symbol"], "name": m["name"],
            "state": state_of.get(m["symbol"]) or "未判定",
            "amt": m["amount_20d"], "te": m["te_bp"],
            "r60": m["ret_60d"], "dfl": m["dist_from_low"], "dd": m["drawdown"],
            "lead": m["is_leader"],
        })
    dist: dict[str, int] = {}
    for m in members:
        dist[m["state"]] = dist.get(m["state"], 0) + 1
    order = ["上升", "顶部形成", "区间", "下跌", "底部形成", "未判定"]
    mix = sorted(dist.items(), key=lambda kv: (-kv[1], order.index(kv[0]) if kv[0] in order else 9))
    rows.append({
        "theme": g["theme"], "cat": "宽基" if g["category"] == "broad" else "行业",
        "n": g["n"], "leader": g["leader_name"], "leader_sym": g["leader"],
        "amt": g["amount_20d"], "spread": g["spread_60d_bp"], "te": g["te_median_bp"],
        "mix": mix, "members": members,
    })

DATA = json.dumps({"asOf": G["as_of"], "summary": G["summary"], "rows": rows},
                  ensure_ascii=False)

HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>ETF 生命周期 · 折叠视图样张</title>
<style>
:root{
  --bg-base:240 20% 99%; --bg-surface:0 0% 100%; --bg-elevated:240 20% 97%;
  --border:240 6% 90%; --foreground:240 10% 8%; --secondary:240 4% 46%;
  --accent:217 91% 60%; --warning:32 95% 50%; --danger:4 87% 60%;
  --bull:4 87% 60%; --bear:152 67% 45%;
}
@media (prefers-color-scheme:dark){
  :root{ --bg-base:240 6% 8%; --bg-surface:240 5% 11%; --bg-elevated:240 5% 15%;
    --border:240 5% 22%; --foreground:0 0% 96%; --secondary:240 4% 62%; }
}
*{box-sizing:border-box}
body{margin:0;background:hsl(var(--bg-base));color:hsl(var(--foreground));
  font:13px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;}
.wrap{max-width:1400px;margin:0 auto;padding:24px 28px 56px}
.eyebrow{font-size:10px;letter-spacing:.12em;color:hsl(var(--secondary))}
h1{font-size:18px;font-weight:500;margin:2px 0 0}
.sub{font-size:10px;color:hsl(var(--secondary));margin-top:4px}
.tabs{display:flex;gap:2px;margin:18px 0 0;border-bottom:1px solid hsl(var(--border))}
.tab{font-size:13px;padding:7px 12px;color:hsl(var(--secondary));cursor:pointer;border-bottom:2px solid transparent}
.tab.on{color:hsl(var(--foreground));border-bottom-color:hsl(var(--accent))}
.bar{display:flex;align-items:center;gap:12px;margin:16px 0 12px;flex-wrap:wrap}
.seg{display:inline-flex;border:1px solid hsl(var(--border));border-radius:6px;overflow:hidden}
.seg button{font:inherit;font-size:11px;padding:5px 11px;background:transparent;border:0;cursor:pointer;
  color:hsl(var(--secondary))}
.seg button.on{background:hsl(var(--bg-elevated));color:hsl(var(--foreground))}
.stats{display:flex;gap:26px;margin-left:auto}
.stat{text-align:right}
.stat b{display:block;font-size:14px;font-weight:500;font-variant-numeric:tabular-nums;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.stat span{font-size:10px;color:hsl(var(--secondary));letter-spacing:.04em}
.panel{background:hsl(var(--bg-surface));border:1px solid hsl(var(--border));border-radius:8px}
.panel-head{display:flex;align-items:baseline;gap:8px;padding:12px 14px;border-bottom:1px solid hsl(var(--border))}
.panel-head b{font-size:14px;font-weight:500}
.panel-head span{font-size:10px;color:hsl(var(--secondary))}
table{width:100%;border-collapse:collapse}
th{font-size:10px;font-weight:400;letter-spacing:.04em;color:hsl(var(--secondary));
  text-align:left;padding:8px 10px;border-bottom:1px solid hsl(var(--border));white-space:nowrap}
td{font-size:11px;padding:7px 10px;border-bottom:1px solid hsl(var(--border)/.6);vertical-align:middle}
.num{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-variant-numeric:tabular-nums;text-align:right}
tr.g{cursor:pointer}
tr.g:hover{background:hsl(var(--bg-elevated))}
tr.g.open{background:hsl(var(--bg-elevated))}
.caret{display:inline-block;width:10px;color:hsl(var(--secondary));transition:transform .12s}
tr.g.open .caret{transform:rotate(90deg)}
.theme{font-weight:500;font-size:12px}
.chip{display:inline-block;font-size:10px;padding:1px 6px;border-radius:4px;
  background:hsl(var(--bg-elevated));color:hsl(var(--secondary));border:1px solid hsl(var(--border))}
.mix{display:inline-flex;gap:6px;font-size:10px;color:hsl(var(--secondary))}
.mix i{font-style:normal;font-variant-numeric:tabular-nums}
tr.m{display:none;background:hsl(var(--bg-base))}
tr.m.show{display:table-row}
tr.m td{font-size:11px;padding:6px 10px}
tr.m td:first-child{padding-left:34px}
.lead{color:hsl(var(--accent))}
.bull{color:hsl(var(--bull))}
.bear{color:hsl(var(--bear))}
.muted{color:hsl(var(--secondary))}
.note{margin-top:14px;border-left:2px solid hsl(var(--warning));padding:8px 12px;font-size:11px;
  color:hsl(var(--secondary));background:hsl(var(--warning)/.06);border-radius:0 6px 6px 0}
.note b{color:hsl(var(--foreground));font-weight:500}
.costbar{height:3px;border-radius:2px;background:hsl(var(--accent)/.55);display:inline-block;vertical-align:middle}
</style></head><body><div class="wrap">

<div class="eyebrow">ETF 生命周期 · 结构位置 · 谁在什么阶段</div>
<h1>ETF 生命周期</h1>
<div class="sub">同一指数被列了 4–22 次；折叠之后才是选择。</div>

<div class="tabs">
  <div class="tab">底部形成</div>
  <div class="tab on">全部</div>
  <div class="tab">实测</div>
  <div class="tab">网格</div>
  <div class="tab">规则</div>
</div>

<div class="bar">
  <div class="seg"><button class="on" onclick="setMode('fold')">按主题折叠</button><button onclick="setMode('all')">全部标的</button></div>
  <div class="stats">
    <div class="stat"><b id="s1">—</b><span>标的</span></div>
    <div class="stat"><b id="s2">—</b><span>主题组</span></div>
    <div class="stat"><b id="s3">—</b><span>组内 60 日极差中位</span></div>
    <div class="stat"><b id="s4">—</b><span>跟踪偏差中位</span></div>
  </div>
</div>

<div class="panel">
  <div class="panel-head"><b>主题组</b><span id="panelSub">点组头展开成员；数字全部可横向比较</span></div>
  <table>
    <thead><tr>
      <th style="width:190px">主题</th><th style="width:52px">类别</th><th style="width:44px">只数</th>
      <th>组内状态</th><th>代表（20 日额最大）</th>
      <th style="width:92px;text-align:right">20 日均额</th>
      <th style="width:96px;text-align:right">60 日极差</th>
      <th style="width:88px;text-align:right">跟踪偏差</th>
    </tr></thead>
    <tbody id="tb"></tbody>
  </table>
</div>

<div class="note">
  <b>口径</b>　费率与规模<b>本地暂无数据源</b>，列位已留（成员行里显示为 —），补源后不改版式。
  跟踪偏差 = 相对组内龙头的日收益差<b>稳健 σ</b>（MAD→σ，非年化），已剔除无成交日与除息跳空；
  60 日极差仍含除息，只用来标「同一指数也会差多少」。距本轮低点为<b>纯描述</b>，不上色、不进排序。
</div>

<script>
const D = __DATA__;
function money(v){
  if(v==null) return '—';
  if(v>=1e8) return (v/1e8).toFixed(2)+' 亿';
  if(v>=1e4) return (v/1e4).toFixed(0)+' 万';
  return v.toFixed(0);
}
const pct=(v,d=2)=> v==null?'—':(v*100).toFixed(d)+'%';
const bp=(v)=> v==null?'—':(v>0?'+':'')+v.toFixed(0);
let open=new Set([0]);
function render(){
  const tb=document.getElementById('tb');
  tb.innerHTML=D.rows.map((g,i)=>{
    const isOpen=open.has(i);
    const mix=g.mix.slice(0,3).map(([k,v])=>`<i>${k} ${v}</i>`).join(' ');
    const head=`<tr class="g ${isOpen?'open':''}" onclick="toggle(${i})">
      <td><span class="caret">▶</span> <span class="theme">${g.theme}</span></td>
      <td><span class="chip">${g.cat}</span></td>
      <td class="num">${g.n}</td>
      <td><span class="mix">${mix}</span></td>
      <td><span class="lead">${g.leader}</span> <span class="muted">${g.leader_sym}</span></td>
      <td class="num">${money(g.amt)}</td>
      <td class="num">${bp(g.spread)} bp</td>
      <td class="num">${g.te==null?'—':g.te.toFixed(1)} bp</td></tr>`;
    const mem=g.members.map(m=>{
      const w=Math.max(2,Math.min(100,(m.amt/Math.max(...g.members.map(x=>x.amt)))*100));
      return `<tr class="m ${isOpen?'show':''}">
        <td class="num" style="color:hsl(var(--secondary))">${m.symbol}</td>
        <td class="${m.lead?'lead':''}">${m.name}</td>
        <td class="muted">${m.state}</td>
        <td><span class="costbar" style="width:${w}%"></span></td>
        <td class="num">${money(m.amt)}</td>
        <td class="num muted">—</td>
        <td class="num">${m.te==null?'—':m.te.toFixed(1)} bp</td>
        <td class="num ${m.r60>0?'bull':(m.r60<0?'bear':'')}">${pct(m.r60)}</td>
        <td class="num muted">${pct(m.dfl,1)}</td>
        <td class="num muted">${pct(m.dd,1)}</td></tr>`;}).join('');
    return head+mem;
  }).join('');
  document.getElementById('s1').textContent=D.summary.etfs;
  document.getElementById('s2').textContent=D.summary.groups;
  document.getElementById('s3').textContent=D.summary.spread_60d_median_bp+' bp';
  document.getElementById('s4').textContent=D.summary.te_median_bp+' bp';
}
function toggle(i){ open.has(i)?open.delete(i):open.add(i); render(); }
function setMode(m){
  document.querySelectorAll('.seg button').forEach(b=>b.classList.remove('on'));
  event.target.classList.add('on');
  document.querySelectorAll('tr.m').forEach(r=>r.classList.toggle('show', m==='all'||r.classList.contains('show')));
  document.getElementById('panelSub').textContent = m==='all' ? '全部标的（未折叠）' : '点组头展开成员；数字全部可横向比较';
}
render();
</script>
</div></body></html>"""

out = ROOT / "docs" / "etf-lifecycle-fold-20261213.html"
out.write_text(HTML.replace("__DATA__", DATA), encoding="utf-8")
print(f"写入 {out}  rows={len(rows)}")
