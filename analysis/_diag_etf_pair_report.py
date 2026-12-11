"""生成「ETF 一招鲜：同指数配对收敛」报告。"""
from __future__ import annotations

import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "data" / "research" / "national_team"
OUT = ROOT / "docs" / "structural-edge" / "etf-pair-convergence-20261211.html"

CSS = """
:root{--bg:#fbfbf9;--card:#fff;--ink:#1b1f24;--mut:#6b7280;--line:#e6e3dc;--accent:#8a5a2b;
--up:#c0392b;--down:#0a7d4f;--soft:#f5f2ea;--warn:#b8860b}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--card:#1b1e22;--ink:#e8e6e1;--mut:#9aa0a6;
--line:#2c3036;--accent:#d3a46a;--up:#e06c5f;--down:#4fbf8f;--soft:#23262b;--warn:#d9a441}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.68 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;
padding:38px 18px 70px}
.wrap{max-width:1060px;margin:0 auto}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:15px;margin:32px 0 10px;padding-left:10px;border-left:3px solid var(--accent)}
.sub{color:var(--mut);font-size:12.8px;margin-bottom:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:auto;margin-bottom:16px}
table{width:100%;border-collapse:collapse;font-size:12.5px;min-width:700px}
caption{text-align:left;padding:12px 15px 8px;font-size:12.5px;font-weight:600;color:var(--accent)}
th,td{padding:7px 11px;border-top:1px solid var(--line);white-space:nowrap;text-align:left}
thead th{background:var(--soft);font-size:11.5px;border-top:none;font-weight:600}
tbody tr:hover{background:var(--soft)}
td.num{font-variant-numeric:tabular-nums;text-align:right}
.up{color:var(--up)}.down{color:var(--down)}.warn{color:var(--warn)}
.note-box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 17px;
font-size:12.8px;color:var(--mut);margin-bottom:16px}
.note-box b{color:var(--ink)}
.note-box ul{margin:7px 0 0 17px;padding:0}
.note-box li{margin:5px 0}
code{background:var(--soft);padding:1px 5px;border-radius:3px;font-size:11.5px}
.big{font-size:19px;font-weight:600;font-variant-numeric:tabular-nums}
"""


def main() -> None:
    r = pd.read_parquet(RES / "etf_pair_convergence.parquet")

    top = r.nlargest(10, "均值%")
    rows = ""
    for _, x in top.iterrows():
        rows += (
            f'<tr><td>{x["index"]}</td><td class="num">{x["A"]}</td><td class="num">{x["B"]}</td>'
            f'<td class="num">{int(x["n"])}</td>'
            f'<td class="num down">{x["均值%"]:+.2f}%</td>'
            f'<td class="num">{x["胜率%"]:.0f}%</td>'
            f'<td class="num">{x["平均天"]:.1f}</td>'
            f'<td class="num">{x["最差%"]:+.2f}%</td></tr>'
        )

    bottom = r.nsmallest(6, "均值%")
    brows = ""
    for _, x in bottom.iterrows():
        brows += (
            f'<tr><td>{x["index"]}</td><td class="num">{x["A"]}</td><td class="num">{x["B"]}</td>'
            f'<td class="num">{int(x["n"])}</td>'
            f'<td class="num up">{x["均值%"]:+.2f}%</td>'
            f'<td class="num">{x["胜率%"]:.0f}%</td>'
            f'<td class="num">{x["平均天"]:.1f}</td>'
            f'<td class="num">{x["最差%"]:+.2f}%</td></tr>'
        )

    html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ETF 同指数配对收敛</title><style>{CSS}</style></head><body><div class="wrap">
<h1>ETF 的一招鲜：同指数配对收敛</h1>
<div class="sub">37 对（同指数、日收益相关 ≥0.95、日均额 ≥1 亿）· 291 笔信号 ·
2026-02 ~ 2026-12 · 全部份额拆分复权（阈值 0.30）· 扣双边万1</div>

<div class="note-box" style="border-color:var(--accent)">
<b>先回答「有没有」：有，但它是薄的。</b>
<br><br>
<b>对冲版</b>（买便宜的那只、卖贵的那只）：每笔 <span class="big">+0.346%</span>，胜率 92%，平均持有 7.4 天。
把 z 阈值从 1.5 调到 2.5，收益从 +0.265% 单调升到 +0.477%——<b>不是过拟合，是真结构</b>。
<br><br>
<b>但个人做不了融券</b>，所以换算成可执行的「底仓再平衡版」（两侧各 50%、偏离时调到 30/70）：
220 个交易日平均超额 <span class="big">+0.44pp</span>，37 对里 35 对为正。
全切（0/100）能到 +1.10pp，<b>年化也就 1.25% 量级</b>。
<br><br>
<b>它是真的，但它薄到需要精准执行才留得下。</b>这恰好符合「一招鲜」的老规律：
厚的地方有机构在守，个人够得着的结构性错位，edge 都薄。
</div>

<h2>一 · 它为什么是真的：净值锚是同一个</h2>
<div class="note-box">
两只 ETF 跟踪同一个指数，它们背后是<b>同一篮子股票、同一个净值</b>。
二级市场价格可以短期偏离（谁买的人多谁就贵一点），但净值的锚是共享的。
所以 <code>log(P_A / P_B)</code> 必然均值回归——<b>这是机制，不是统计巧合</b>。
<br><br>
这和「折价越大越买」有本质区别：后者是<b>单边</b>押注「折价会收敛」，
但折价本身可能继续走阔（2026 年 3 月那篇复盘就举了信用债 ETF 的例子：初始折价最大的，
贴水率反而继续变大）。<b>配对是双边对冲，把方向剥离，只赚两只之间的差。</b>
</div>

<h2>二 · 对冲版：每笔 +0.346%，参数单调</h2>
<div class="card"><table>
<caption>37 对，信号 |z|≥阈值，平仓 |z|≤0.5 或持 30 天，扣双边万1</caption>
<thead><tr><th>z 入场</th><th>z 平仓</th><th>笔数</th><th>均值</th><th>中位</th>
<th>胜率</th><th>平均持有</th><th>最差</th></tr></thead>
<tbody>
<tr><th>1.5</th><td class="num">0.5</td><td class="num">520</td><td class="num down">+0.265%</td>
<td class="num">+0.242%</td><td class="num">93.1%</td><td class="num">6.2</td>
<td class="num up">−5.9%</td></tr>
<tr><th>2.0</th><td class="num">0.5</td><td class="num">291</td><td class="num down">+0.346%</td>
<td class="num">+0.303%</td><td class="num">92.1%</td><td class="num">7.4</td>
<td class="num up">−8.3%</td></tr>
<tr><th>2.5</th><td class="num">0.5</td><td class="num">152</td><td class="num down">+0.477%</td>
<td class="num">+0.380%</td><td class="num">91.4%</td><td class="num">8.6</td>
<td class="num up">−8.3%</td></tr>
<tr><th>2.0</th><td class="num">1.0</td><td class="num">334</td><td class="num down">+0.328%</td>
<td class="num">+0.295%</td><td class="num">93.4%</td><td class="num">4.7</td>
<td class="num up">−6.5%</td></tr>
<tr><th>2.0</th><td class="num">0.0</td><td class="num">134</td><td class="num down">+0.092%</td>
<td class="num">+0.220%</td><td class="num">70.9%</td><td class="num">30.0</td>
<td class="num up">−8.3%</td></tr>
</tbody></table></div>

<div class="note-box">
<b>阈值越严，收益越高</b>（1.5 → 2.0 → 2.5：+0.265% → +0.346% → +0.477%），
这是<b>单调关系</b>，不是「某个参数刚好为正」的拟合特征。
<br><br>
唯一的例外是 z_out=0（不提前平仓、硬等 30 天）：均值掉到 +0.092%，
因为 <b>z 停在 0 附近不动的时间是最贵的</b>——仓位占着、价差没走完。
所以「到 0.5 就走」比「等完全收敛」更好。
</div>

<h2>三 · 最好的 10 对与最差的 6 对</h2>
<div class="card"><table>
<caption>对冲版，z_in=2.0</caption>
<thead><tr><th>指数</th><th>A</th><th>B</th><th>笔数</th><th>均值</th>
<th>胜率</th><th>平均天</th><th>最差</th></tr></thead>
<tbody>{rows}</tbody></table></div>

<div class="card"><table>
<thead><tr><th>指数</th><th>A</th><th>B</th><th>笔数</th><th>均值</th>
<th>胜率</th><th>平均天</th><th>最差</th></tr></thead>
<tbody>{brows}</tbody></table></div>

<div class="note-box">
<b>29/35 对均值为正（83%）。</b>这个一致性是它最可信的地方——
不是靠某一对撑起来的。
<br><br>
<b>但不要按这张表去挑「最好的 10 对」。</b>
这正是我上一轮踩过的坑：用同一段数据挑赢家、又在同一段数据上验证。
<b>正确用法是全都做、或者随机做</b>，接受 +0.44pp 这个期望；挑最优对是样本内选择。
</div>

<h2>四 · 可执行版本：底仓再平衡（不做空）</h2>
<div class="card"><table>
<caption>两侧各 50% 起，|z|≥2 时调到「低/高」，|z|≤0.5 回 50/50，扣双边万1，220 个交易日</caption>
<thead><tr><th>调整幅度</th><th>平均超额</th><th>中位超额</th><th>超额为正比例</th><th>最差配对</th></tr></thead>
<tbody>
<tr><th>40/60（微调）</th><td class="num down">+0.22pp</td><td class="num">+0.25pp</td>
<td class="num">95%</td><td class="num up">−0.46pp</td></tr>
<tr><th>30/70</th><td class="num down">+0.44pp</td><td class="num">+0.50pp</td>
<td class="num">95%</td><td class="num up">−0.93pp</td></tr>
<tr><th>20/80</th><td class="num down">+0.66pp</td><td class="num">+0.75pp</td>
<td class="num">95%</td><td class="num up">−1.39pp</td></tr>
<tr><th>0/100（全切）</th><td class="num down">+1.10pp</td><td class="num">+1.26pp</td>
<td class="num">95%</td><td class="num up">−2.30pp</td></tr>
</tbody></table></div>

<div class="note-box">
<b>单调递增，且 95% 的配对为正。</b>这个一致性很硬。
<br><br>
<b>但换成年化，它只有 0.5%–1.25%。</b>
220 个交易日里 +0.44pp 到 +1.10pp，摊到一年就是这个量级。
原因是：这个超额是<b>相对「两只都拿着不动」</b>的，
而两只都拿着不动本身是 −21.99%（2026 年市场跌了）。
<span class="big">策略没有把 −22% 变成 +1%，它把 −22% 变成了 −21.5%。</span>
<br><br>
这是它和「底仓 T 收割」最大的区别：<b>配对不改变方向暴露，只优化两腿之间的配比；</b>
底仓 T 试图在方向上赚钱。前者是「少亏一点」，后者是「赌方向」。
</div>

<h2>五 · 为什么它薄：三把锁全中</h2>
<div class="note-box">
<b>① 容量锁。</b>同指数 ETF 的价差通常 <0.5%（套利机制在压），只有极端时才到 2σ。
15 万能进出，500 万会把价差买平。<b>这是它薄的根本原因——厚的部分被套利商占着。</b>
<br><br>
<b>② 反身性锁。</b>这种配对不是秘密，券商自营和量化早就在做。
它之所以还留着一点，是因为<b>每对的绝对金额太小</b>，大机构看不上。
一旦更多人做，价差会被压到成本以下。
<br><br>
<b>③ 负和锁（部分）。</b>它赚的钱不是零和——因为两腿净值相同，收敛是真实的价值回归。
但对<b>单个配对</b>来说，对手盘就是那个在溢价时追高的散户。
</div>

<h2>六 · 必须承认的局限</h2>
<div class="note-box">
<ul>
<li><b>只有 2026 一年的数据（291 笔）。</b>ETF 日线始于 2025-11，滚动 60 日 z 要到 2026-02 才有信号。
这是一段样本，不是一个周期。5 年验证做不了，因为「同指数多 ETF」是最近才密集出现的现象。</li>
<li><b>滑点没充分计入。</b>扣的是万1双边，但 0/100 全切时一次换掉 100% 仓位，
真实冲击成本会更高。按 40/60 微调算更保守。</li>
<li><b>没有考虑融券成本</b>（对冲版需要）。A 股 ETF 融券年化 8%+，且券源不稳定——
所以对冲版对个人基本不可行，底仓版才是现实路径。</li>
<li><b>配对选择有幸存者偏差</b>：37 对是从「当前还在交易的、日均额 ≥1 亿的」里选的。
清盘或缩量的 ETF 不在样本内。</li>
<li><b>z 的正态假设</b>：价差分布有厚尾，|z|&gt;2 的频率会比正态高，这既带来更多信号，
也意味着「继续偏离」的概率不小（最差配对 −2.30pp）。</li>
</ul>
</div>

<h2>七 · 一句话</h2>
<div class="note-box" style="border-color:var(--accent)">
<b>这是我在本地数据里找到的唯一一个「机制上必然成立、且个人够得着」的 ETF 结构。</b>
<br><br>
它不靠预测、不靠择时、不承担方向——只赚「同一个净值、两个价格」之间的收敛。
但它只有年化 1% 量级，而且要求你<b>两只都持有、且愿意在别人的情绪最极端时逆向调整</b>。
<br><br>
如果你要找「能靠它赚钱」的一招鲜，这个不是。如果你要找「不会死、能一直做、且能验证」的一招鲜，
这个勉强算。<b>它的价值不在收益，在于它是这一轮唯一一个期望为正、且能从机制上解释清楚的东西。</b>
</div>

<div class="note-box" style="margin-top:20px">
<b>可复现。</b><code>analysis/_diag_etf_pair_convergence.py</code>（对冲版）、
<code>analysis/_diag_etf_pair_rebalance.py</code>（底仓版 + 参数敏感度）。
数据 <code>etf_pair_convergence.parquet</code> / <code>etf_pair_rebalance.parquet</code>。
</div>
</div></body></html>"""
    OUT.write_text(html, encoding="utf-8")
    print("written", OUT, OUT.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
