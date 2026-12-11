"""生成 ETF 回归锚清单 HTML。"""
from __future__ import annotations

import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "data" / "research" / "national_team"
OUT = ROOT / "docs" / "structural-edge" / "etf-anchor-list-20261211.html"

CSS = """
:root{--bg:#fbfbf9;--card:#fff;--ink:#1b1f24;--mut:#6b7280;--line:#e6e3dc;--accent:#8a5a2b;
--up:#c0392b;--down:#0a7d4f;--soft:#f5f2ea;--warn:#b8860b}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--card:#1b1e22;--ink:#e8e6e1;--mut:#9aa0a6;
--line:#2c3036;--accent:#d3a46a;--up:#e06c5f;--down:#4fbf8f;--soft:#23262b;--warn:#d9a441}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;
padding:38px 18px 70px}
.wrap{max-width:1120px;margin:0 auto}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:15px;margin:32px 0 10px;padding-left:10px;border-left:3px solid var(--accent)}
.sub{color:var(--mut);font-size:12.8px;margin-bottom:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:auto;margin-bottom:16px}
table{width:100%;border-collapse:collapse;font-size:12.5px;min-width:900px}
caption{text-align:left;padding:12px 15px 8px;font-size:12.5px;font-weight:600;color:var(--accent);
position:sticky;left:0}
th,td{padding:6px 10px;border-top:1px solid var(--line);white-space:nowrap;text-align:left}
thead th{background:var(--soft);font-size:11.5px;border-top:none;font-weight:600;position:sticky;top:0}
tbody tr:hover{background:var(--soft)}
td.num{font-variant-numeric:tabular-nums;text-align:right}
.up{color:var(--up)}.down{color:var(--down)}.warn{color:var(--warn)}
.tag{display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;font-weight:600}
.tA{background:rgba(10,125,79,.14);color:var(--down)}
.tB{background:rgba(138,90,43,.14);color:var(--accent)}
.tC{background:rgba(184,134,11,.16);color:var(--warn)}
.tD{background:rgba(192,57,43,.12);color:var(--up)}
.note-box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 17px;
font-size:12.8px;color:var(--mut);margin-bottom:16px}
.note-box b{color:var(--ink)}
.note-box ul{margin:7px 0 0 17px;padding:0}
.note-box li{margin:4px 0}
code{background:var(--soft);padding:1px 5px;border-radius:3px;font-size:11.5px}
"""


def main() -> None:
    df = pd.read_parquet(RES / "etf_anchor_list.parquet")
    ok5 = df[["过1_价格", "过2_额", "过3_振幅", "过4_占比", "过5_出清"]].all(axis=1)
    cand = df[ok5 & df["过6_锚"] & df["判定"].str.startswith(("A", "B", "C", "D"))].copy()
    cand = cand.sort_values("5日浮亏P90%", ascending=False)

    rows = ""
    for _, r in cand.iterrows():
        lv = r["判定"][0]
        dd_cls = "down" if r["5日浮亏P90%"] > -9 else "up"
        rows += (
            f'<tr><td><span class="tag t{lv}">{r["判定"]}</span></td>'
            f'<td class="num">{r["symbol"]}</td><td>{r["name"]}</td>'
            f'<td class="num">{r["价格"]:.3f}</td>'
            f'<td class="num">{r["tick数@0.8%"]:.1f}</td>'
            f'<td class="num">{r["日均额亿"]:.1f}</td>'
            f'<td class="num">{r["20日振幅%"]:.2f}%</td>'
            f'<td class="num">{r["5日浮亏中位%"]:.1f}%</td>'
            f'<td class="num {dd_cls}">{r["5日浮亏P90%"]:.1f}%</td>'
            f'<td class="num up">{r["未出清最深%"]:.1f}%</td>'
            f'<td>{r["ind"]}</td>'
            f'<td class="num">{r["120日超额pp"]:+.1f}pp</td>'
            f'<td class="num">{r["跑赢率%"]:.0f}%</td></tr>'
        )

    # 每行业一只
    best = cand.sort_values(["5日浮亏P90%", "日均额亿"], ascending=[False, False]).drop_duplicates("ind")
    best_rows = ""
    for _, r in best.iterrows():
        lv = r["判定"][0]
        best_rows += (
            f'<tr><td><span class="tag t{lv}">{r["判定"]}</span></td>'
            f'<td>{r["ind"]}</td><td class="num">{r["symbol"]}</td><td>{r["name"]}</td>'
            f'<td class="num">{r["价格"]:.3f}</td><td class="num">{r["日均额亿"]:.1f}</td>'
            f'<td class="num">{r["5日浮亏P90%"]:.1f}%</td>'
            f'<td class="num">{r["120日超额pp"]:+.1f}pp</td>'
            f'<td class="num">{r["跑赢率%"]:.0f}%</td></tr>'
        )

    n_a = (df["判定"].str.startswith("A")).sum()
    n_b = (df["判定"].str.startswith("B")).sum()
    n_c = (df["判定"].str.startswith("C")).sum()
    n_d = (df["判定"].str.startswith("D")).sum()

    html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ETF 回归锚清单</title><style>{CSS}</style></head><body><div class="wrap">
<h1>ETF 回归锚清单</h1>
<div class="sub">v2 五条口径 + 第 6 条（行业回归锚） · 短期指标用 ETF 自身 13 个月复权日线 ·
锚用该 ETF 映射行业的 2021–2026 合成指数 · 数据截至 2026-12-10</div>

<div class="note-box"><b>先读这三条，否则表格会误读。</b>
<ul>
<li><b>① 已对份额拆分复权。</b>2026 年这批 ETF 多次拆分（515880 一拆三、588890 先一拆二再一拆三、
159995 与 512480 一拆二），未复权会把拆分日算成暴跌，凭空造出 −80% 深套和 100% 出清率。
复权后 588890 的深套从 −80.6% 修正为 −45.4%。</li>
<li><b>② 出清率在这个价差下没有区分度。</b>0.8% 目标对上 2–6% 的日振幅，60 日内几乎必然触及，
所有标的都是 100%、中位 1 天。真正有区分度的是 <b>买入后 5 日浮亏 P90</b>——
它衡量你「买进去就被套」的典型深度，这才是做 T 的真实体验。</li>
<li><b>③ 锚是行业代理，不是 ETF 净值。</b>ETF 跟踪指数与同花顺行业不是一一对应，
跟踪误差和成分调整都没算。这一条决定了清单是「方向」不是「承诺」。</li>
</ul></div>

<h2>一 · 分档清单（{len(cand)} 只，按「买入后 5 日浮亏 P90」排序）</h2>
<div class="card"><table>
<caption>A/B/C/D 四档由单次典型浮亏决定：A &gt;−6%（底仓 30%）、B &gt;−9%（15%）、
C &gt;−12%（8%）、D ≤−12%（不做）</caption>
<thead><tr><th>档</th><th>代码</th><th>名称</th><th>价格</th><th>0.8%需tick</th>
<th>日均额亿</th><th>20日振幅</th><th>5日浮亏中位</th><th>5日浮亏P90</th><th>未出清最深</th>
<th>对应行业</th><th>锚超额</th><th>跑赢率</th></tr></thead>
<tbody>{rows}</tbody></table></div>

<div class="note-box"><b>分档结果：A 档 0 只、B 档 4 只、C 档 16 只、D 档 12 只。</b>
A 档（单次浮亏 &gt;−6%）一只都没有——在 2% 以上日振幅的标的上，这是结构性的：
振幅够大才做得动 T，而振幅大必然带来更深的单次浮亏。这个权衡绕不过去。</div>

<h2>二 · 每个行业只留一只</h2>
<div class="card"><table>
<caption>同行业多只 ETF 时，取浮亏最浅、流动性最好的</caption>
<thead><tr><th>档</th><th>行业</th><th>代码</th><th>名称</th><th>价格</th>
<th>日均额亿</th><th>5日浮亏P90</th><th>锚超额</th><th>跑赢率</th></tr></thead>
<tbody>{best_rows}</tbody></table></div>

<h2>三 · 最实用的六只</h2>
<div class="note-box">
<b>按「浮亏最浅 + 流动性够 + 锚有效」三条同时看，只剩这六只：</b>
<ul>
<li><b>515220 煤炭ETF</b>（7.9 亿/日，振幅 2.02%，P90 −6.6%，锚 +8.3pp）——
唯一接近 A 档的。2026 H2 六载体里唯一正收益（+3.88%），也是 v2 唯一被数据支持的标的。</li>
<li><b>159326 电网设备ETF华夏</b>（9.7 亿/日，振幅 2.50%，P90 −8.0%，锚 +3.4pp）——
锚偏弱（+3.4pp，刚过 60% 线），但浮亏浅、流动性好。</li>
<li><b>516510 云计算ETF易方达</b>（1.55 亿/日，振幅 3.79%，P90 −8.0%，锚 +9.3pp）——
锚较强，浮亏可接受，但日均额刚过 1 亿线，15 万进出可以，放大要谨慎。</li>
<li><b>512480 半导体ETF国联安</b>（15.2 亿/日，振幅 4.94%，P90 −10.9%，锚 +10.0pp）——
流动性最好的行业 ETF 之一，锚强，但浮亏接近 −11%，只能小底仓。</li>
<li><b>159819 人工智能ETF易方达</b>（6.3 亿/日，振幅 3.88%，P90 −9.5%，锚 +9.3pp）——
就是 v2 判为「不做」的那只。长期口径它有锚，短期浮亏 −9.5% 比半导体浅。</li>
<li><b>588170 科创半导体ETF华夏</b>（38.5 亿/日，全市场行业 ETF 流动性第一，但 P90 −16.0%）——
<b>列入「已知陷阱」</b>：流动性最好、锚也不差，单次常亏 −16%，碰一次就把十笔的利润吐回去。</li>
</ul>
</div>

<h2>四 · 被排除的（说明理由，避免反复重查）</h2>
<div class="card"><table>
<thead><tr><th>类别</th><th>代表</th><th>为什么排除</th></tr></thead>
<tbody>
<tr><td>宽基</td><td>510300、510500、159915、588000</td>
<td>锚口径不适用（本身是市场），且 1.5% 目标下 510300 出清率仅 73.1%、中位 4 天，T 效率最差</td></tr>
<tr><td>债券/货币</td><td>511360 短融、511880 银华日利、大批科创债 ETF</td>
<td>振幅 &lt;0.5%，无 T 空间；它们的用途是「空仓期的资金容器」，不是标的</td></tr>
<tr><td>跨境</td><td>513310 中韩半导体、513090 香港证券、159941 纳指</td>
<td>免底仓可 T+0，但有溢价风险，本地无 IOPV 数据，<b>未验收</b></td></tr>
<tr><td>商品</td><td>518880 黄金、159981 能源化工</td><td>无行业回归锚（商品与股票定价机制不同）</td></tr>
<tr><td>风格</td><td>512890 红利低波、515180 红利、159263 价值</td>
<td>跨行业组合，没有单一行业锚可比；且红利类振幅通常 &lt;2%</td></tr>
<tr><td>无锚行业</td><td>512400 有色、515210 钢铁、512200 地产、516160 新能源</td>
<td>锚超额为负或跑赢率 &lt;60%：铜 −1.8pp/23%、钢铁 −6.4pp/36%、白酒 −12.7pp/26%</td></tr>
</tbody></table></div>

<div class="note-box" style="border-color:var(--accent)">
<b>一句话。</b>
按这套判据，<b>能做的只有 20 只，值得做的只有 5–6 只</b>，而且没有一只能给 30% 底仓
（唯一接近的是 515220 煤炭）。
<br><br>
这不是判据太严，是<b>「高振幅」和「低浮亏」在结构上互斥</b>：
日振幅 4.9% 的半导体，0.8% 目标当天就能触及，但买进去也可能当天就 −3%；
日振幅 2.0% 的煤炭，浮亏只有 −6.6%，但 0.8% 要抓住当天 40% 的波动。
<br><br>
<b>真正的取舍不是「选哪个 ETF」，是「选浮亏浅还是选出清快」。</b>
数据给的答案是前者——因为出清已经全是 1 天，速度不是瓶颈，浮亏才是。
</div>

<div class="note-box" style="margin-top:20px">
<b>可复现。</b>脚本 <code>analysis/_diag_etf_anchor_list.py</code>，
清单数据 <code>data/research/national_team/etf_anchor_list.parquet</code>。
锚数据 <code>industry_anchor_2021.parquet</code> / <code>industry_anchor_2005.parquet</code>。
</div>
</div></body></html>"""
    OUT.write_text(html, encoding="utf-8")
    print("written", OUT, OUT.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
