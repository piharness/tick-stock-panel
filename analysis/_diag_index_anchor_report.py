"""生成「599 指数 5 年锚」报告 HTML。"""
from __future__ import annotations

import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "data" / "research" / "national_team"
OUT = ROOT / "docs" / "structural-edge" / "etf-index-anchor-5y-20261211.html"

CSS = """
:root{--bg:#fbfbf9;--card:#fff;--ink:#1b1f24;--mut:#6b7280;--line:#e6e3dc;--accent:#8a5a2b;
--up:#c0392b;--down:#0a7d4f;--soft:#f5f2ea;--warn:#b8860b}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--card:#1b1e22;--ink:#e8e6e1;--mut:#9aa0a6;
--line:#2c3036;--accent:#d3a46a;--up:#e06c5f;--down:#4fbf8f;--soft:#23262b;--warn:#d9a441}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;
padding:38px 18px 70px}
.wrap{max-width:1140px;margin:0 auto}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:15px;margin:32px 0 10px;padding-left:10px;border-left:3px solid var(--accent)}
.sub{color:var(--mut);font-size:12.8px;margin-bottom:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:auto;margin-bottom:16px}
table{width:100%;border-collapse:collapse;font-size:12.5px;min-width:860px}
caption{text-align:left;padding:12px 15px 8px;font-size:12.5px;font-weight:600;color:var(--accent)}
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
    idx = pd.read_parquet(RES / "index_anchor_5y.parquet")
    fin = pd.read_parquet(RES / "etf_final_list.parquet")

    good = fin[fin["档"].str.match(r"^[ABC]$")].copy()
    good = good.sort_values("5日浮亏P90%", ascending=False)

    rows = ""
    for _, r in good.iterrows():
        lv = r["档"][0]
        typ = r["锚类型"]
        tcls = "down" if typ == "绝对" else ("warn" if typ == "仅超额" else "up")
        rows += (
            f'<tr><td><span class="tag t{lv}">{r["档"]}</span></td>'
            f'<td class="num">{r["symbol"]}</td><td>{r["name"]}</td>'
            f'<td class="num">{r["价格"]:.3f}</td><td class="num">{r["日均额亿"]:.1f}</td>'
            f'<td class="num">{r["20日振幅%"]:.2f}%</td>'
            f'<td class="num {"" if r["5日浮亏P90%"] < -9 else "down"}">{r["5日浮亏P90%"]:.1f}%</td>'
            f'<td class="num">{r["锚指数"]}</td>'
            f'<td class="num">{r["锚绝对%"]:.1f}%</td>'
            f'<td class="num">{r["锚正收益率%"]:.0f}%</td>'
            f'<td class="num">{r["锚超额pp"]:+.1f}pp</td>'
            f'<td class="num">{r["锚跑赢%"]:.0f}%</td>'
            f'<td class="num {tcls}">{typ}</td>'
            f'<td class="num">{r["corr"]:.3f}</td></tr>'
        )

    top = idx.head(18)
    trows = "".join(
        f'<tr><td class="num">{r.symbol}</td><td>{r.name}</td><td class="num">{r["入场次数"]}</td>'
        f'<td class="num up">{r["120日均值%"]:+.1f}%</td><td class="num">{r["120日正收益%"]:.0f}%</td>'
        f'<td class="num">{r["120日超额%"]:+.1f}pp</td><td class="num">{r["120日跑赢%"]:.0f}%</td>'
        f'<td class="num">{r["120日P10%"]:+.1f}%</td></tr>'
        for _, r in top.iterrows()
    )
    bot = idx.tail(10)
    brows = "".join(
        f'<tr><td class="num">{r.symbol}</td><td>{r.name}</td><td class="num">{r["入场次数"]}</td>'
        f'<td class="num down">{r["120日均值%"]:+.1f}%</td><td class="num">{r["120日正收益%"]:.0f}%</td>'
        f'<td class="num">{r["120日超额%"]:+.1f}pp</td><td class="num">{r["120日跑赢%"]:.0f}%</td>'
        f'<td class="num">{r["120日P10%"]:+.1f}%</td></tr>'
        for _, r in bot.iterrows()
    )

    n_anchor = int(idx["有锚"].sum())
    n_abs = int(((idx["120日均值%"] > 0) & (idx["120日正收益%"] >= 60)).sum())

    html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>指数 5 年锚</title><style>{CSS}</style></head><body><div class="wrap">
<h1>599 个指数 · 5 年回归锚</h1>
<div class="sub">570 个指数日线（新浪源，2021-01-04 ~ 2026-12-10，1478 个交易日）·
基准沪深300 · ETF 按日收益相关性匹配到真实跟踪指数 · 数据截至 2026-12-10</div>

<div class="note-box"><b>这轮补上了上一轮缺的那块：不再用行业合成指数代理，改用 ETF 真正跟踪的指数。</b>
<ul>
<li>上一轮用的是「同花顺行业等权合成」，煤炭算出来 +8.3pp/60%（有锚）。</li>
<li>这轮用「中证煤炭指数」：<b>超额 +5.7pp/50%（不过线），但绝对 +8.0%/正收益 64%（过线）</b>。</li>
<li>同一条数据、两种口径、两个结论。差的不是数据，是<b>权重结构</b>（等权 vs 市值加权）和<b>基准选择</b>。</li>
</ul></div>

<h2>一 · 指数锚 Top 18（跌 20% 后 120 日）</h2>
<div class="card"><table>
<caption>共 {len(idx)} 个指数有足够样本；超额口径有锚 {n_anchor} 个，绝对口径有锚 {n_abs} 个</caption>
<thead><tr><th>代码</th><th>指数</th><th>入场次数</th><th>120日均值</th><th>正收益率</th>
<th>超额</th><th>跑赢率</th><th>P10</th></tr></thead>
<tbody>{trows}</tbody></table></div>

<h2>二 · 最差 10（跌 20% 后继续跌）</h2>
<div class="card"><table>
<thead><tr><th>代码</th><th>指数</th><th>入场次数</th><th>120日均值</th><th>正收益率</th>
<th>超额</th><th>跑赢率</th><th>P10</th></tr></thead>
<tbody>{brows}</tbody></table></div>

<h2>三 · 最终清单：{len(good)} 只</h2>
<div class="card"><table>
<caption>主题类 + v2 五条全过 + 有锚 + 匹配相关 ≥0.90。档位按「买入后 5 日浮亏 P90」</caption>
<thead><tr><th>档</th><th>代码</th><th>名称</th><th>价格</th><th>日均额亿</th><th>20日振幅</th>
<th>5日浮亏P90</th><th>跟踪指数</th><th>绝对</th><th>正收益率</th>
<th>超额</th><th>跑赢率</th><th>锚类型</th><th>corr</th></tr></thead>
<tbody>{rows}</tbody></table></div>

<div class="note-box" style="border-color:var(--accent)">
<b>「绝对」和「仅超额」的区别，是这张表最重要的一列。</b>
<ul>
<li><b>绝对</b>（{int((good["锚类型"]=="绝对").sum())} 只）：跌 20% 后 120 天，绝对收益均值 &gt;0 且正收益概率 ≥60%。
这意味着底仓拿得住——最坏情况是「等回来」，不是「等不回来」。</li>
<li><b>仅超额</b>（{int((good["锚类型"]=="仅超额").sum())} 只）：跑赢沪深300，但绝对可能不涨。
云科技50 绝对 +12.0% 但正收益率只有 57%；科创综指 绝对 +4.5%、正收益率只有 38%。
这意味着「跑赢了下跌的市场」，不等于「涨回来了」。</li>
</ul>
<b>对底仓 T，绝对锚才是底仓不死的保证；超额锚只说明它相对抗跌。</b>
所以这 11 只里，真正能给底仓的是前 5 只（煤炭、计算机、军工、云计算、大数据），
后 6 只只能小底仓或纯做 T。
</div>

<h2>四 · 三个把结果算错的坑（都已修）</h2>
<div class="note-box">
<b>① 东财接口限流。</b>`index_zh_a_hist` 在 akshare 1.20.44 起更名为 `index_zh_hist_em`，
但改名后仍然对本机 IP 限流（提示首次 5 分钟、反复触发 40 分钟以上）。改用新浪 `index_zh_daily_sina`，
570/576 成功，每只约 1.3 秒，6 路并发 2 分 37 秒跑完。
<br><br>
<b>② 基准序列类型错了。</b>第一版 `build_benchmark` 返回的是 `pct_change()`（收益率序列），
调用方却按价格做 `b[t+H]/b[t]-1` 的比值——结果所有超额变成 +1466%、−355% 这种离谱数字。
改成返回<b>价格</b>序列后正常。<b>凡「超额收益算出三位数」，先查基准是不是收益率被当价格用了。</b>
<br><br>
<b>③ ETF 匹配前没复权。</b>588200 科创芯片ETF与 000685 科创芯片指数的相关性算出来只有 0.478。
原因是 2026 年这批 ETF 做了份额拆分（一拆二/一拆三），拆分日 −50% 与指数的正常波动对不上。
复权后相关性回到 0.99，相关性 &lt;0.8 的 ETF 从 80 只降到 26 只。
<br><br>
<b>④ 中证全指（000985）取不到。</b>新浪对该代码返回 0 行，基准退到沪深300。
如果需要真正的全市场基准，得另找源。
</div>

<h2>五 · 方法可复现</h2>
<div class="note-box">
抓取 <code>analysis/_fetch_index_5y.py</code>（6 路并发、断点续传、失败清单
<code>data/index_daily_5y/_failed.json</code>）；
锚计算 <code>analysis/_diag_index_anchor_5y.py</code>；
清单合并 <code>analysis/_diag_etf_final_list.py</code>。
产出 <code>index_anchor_5y.parquet</code> / <code>index_anchor_5y.csv</code> /
<code>etf_index_map.parquet</code> / <code>etf_final_list.parquet</code>。
</div>
</div></body></html>"""
    OUT.write_text(html, encoding="utf-8")
    print("written", OUT, OUT.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
