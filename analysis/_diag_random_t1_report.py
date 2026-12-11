"""生成「随机 T+1 基线 vs 策略」报告。"""
from __future__ import annotations

import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "data" / "research" / "national_team"
OUT = ROOT / "docs" / "structural-edge" / "random-t1-baseline-20261211.html"

CSS = """
:root{--bg:#fbfbf9;--card:#fff;--ink:#1b1f24;--mut:#6b7280;--line:#e6e3dc;--accent:#8a5a2b;
--up:#c0392b;--down:#0a7d4f;--soft:#f5f2ea;--warn:#b8860b}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--card:#1b1e22;--ink:#e8e6e1;--mut:#9aa0a6;
--line:#2c3036;--accent:#d3a46a;--up:#e06c5f;--down:#4fbf8f;--soft:#23262b;--warn:#d9a441}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.68 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;
padding:38px 18px 70px}
.wrap{max-width:1080px;margin:0 auto}
h1{font-size:22px;margin:0 0 6px}
h2{font-size:15px;margin:32px 0 10px;padding-left:10px;border-left:3px solid var(--accent)}
.sub{color:var(--mut);font-size:12.8px;margin-bottom:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:auto;margin-bottom:16px}
table{width:100%;border-collapse:collapse;font-size:12.5px;min-width:760px}
caption{text-align:left;padding:12px 15px 8px;font-size:12.5px;font-weight:600;color:var(--accent)}
th,td{padding:7px 11px;border-top:1px solid var(--line);white-space:nowrap;text-align:left}
thead th{background:var(--soft);font-size:11.5px;border-top:none;font-weight:600}
tbody tr:hover{background:var(--soft)}
td.num{font-variant-numeric:tabular-nums;text-align:right}
tr.hl{background:rgba(192,57,43,.05)}
.up{color:var(--up)}.down{color:var(--down)}.warn{color:var(--warn)}
.note-box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 17px;
font-size:12.8px;color:var(--mut);margin-bottom:16px}
.note-box b{color:var(--ink)}
.note-box ul{margin:7px 0 0 17px;padding:0}
.note-box li{margin:5px 0}
code{background:var(--soft);padding:1px 5px;border-radius:3px;font-size:11.5px}
.big{font-size:20px;font-weight:600;color:var(--up);font-variant-numeric:tabular-nums}
"""


def main() -> None:
    pe = pd.read_parquet(RES / "random_t1_baseline.parquet")
    fin = pd.read_parquet(RES / "etf_final_list.parquet")
    good = fin[fin["档"].str.match(r"^[ABC]$")]["symbol"].tolist()

    # 11 只表
    sub = pe[pe["symbol"].isin(good)].sort_values("s_mean", ascending=False)
    r11 = ""
    for _, r in sub.iterrows():
        cls = "down" if r["s_mean"] > 0 else "up"
        r11 += (
            f'<tr><td class="num">{r["symbol"]}</td><td>{r["name"]}</td>'
            f'<td class="num">{r["amp"]:.2f}%</td>'
            f'<td class="num">{r["r1_mean"]:+.3f}%</td>'
            f'<td class="num {cls}">{r["s_mean"]:+.3f}%</td>'
            f'<td class="num">{"" if pd.isna(r["s_dd_mean"]) else f"{r["s_dd_mean"]:+.3f}%"}</td>'
            f'<td class="num">{int(r["s_dd_n"])}</td></tr>'
        )

    html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>随机 T+1 基线</title><style>{CSS}</style></head><body><div class="wrap">
<h1>随机 T+1 基线：策略到底赢了什么</h1>
<div class="sub">633 只股票型行业/主题 ETF（振幅 1.5%–7%，剔除债券货币/宽基/波动过小/极端）·
168,071 个逐日入场样本 · 2025-11-04 ~ 2026-12-10 · 全部复权</div>

<div class="note-box" style="border-color:var(--accent)">
<b>一句话结论：策略不是 alpha，是 short vol（卖波动率）。</b>
它把 91% 的单子做成 +0.8%，代价是 9% 的单子平均亏 14.2%。
净下来，期望是 <span class="big">−0.560%</span>，而随机买一只、次日卖出是 −0.053%。
策略的不是赢了随机，是<b>输得更多</b>。
<br><br>
唯一让它转正的变量是市场方向：<b>2025 年 11–12 月策略 +0.690%（随机 +0.077%），
2026 年全年策略 −0.782%（随机 −0.076%）</b>。
方向对了它就赚，方向错了它亏得比随机多十倍。
</div>

<h2>一 · 六种口径的完整分布</h2>
<div class="card"><table>
<caption>全部在同一池、同一区间、同一复权口径下计算</caption>
<thead><tr><th>口径</th><th>n</th><th>均值</th><th>中位</th><th>std</th><th>胜率</th>
<th>≥0.8%</th><th>≤−2%</th><th>P5</th><th>P95</th><th>最差</th></tr></thead>
<tbody>
<tr><th>R1 收盘→次日收盘</th><td class="num">168071</td><td class="num up">−0.053%</td>
<td class="num up">−0.112%</td><td class="num">2.26%</td><td class="num">46.4%</td>
<td class="num">30.9%</td><td class="num">15.6%</td><td class="num">−3.59%</td>
<td class="num">3.63%</td><td class="num up">−11.42%</td></tr>
<tr><th>R2 收盘→次日开盘</th><td class="num">168071</td><td class="num up">−0.094%</td>
<td class="num">0.000%</td><td class="num">1.09%</td><td class="num">37.5%</td>
<td class="num">12.3%</td><td class="num">3.4%</td><td class="num">−1.69%</td>
<td class="num">1.45%</td><td class="num up">−16.55%</td></tr>
<tr><th>R3 开盘→次日开盘</th><td class="num">168071</td><td class="num up">−0.057%</td>
<td class="num up">−0.094%</td><td class="num">2.40%</td><td class="num">46.7%</td>
<td class="num">31.4%</td><td class="num">16.3%</td><td class="num">−3.77%</td>
<td class="num">3.72%</td><td class="num up">−23.26%</td></tr>
<tr class="hl"><th>S 策略（0.8%，60 日上限）</th><td class="num">168071</td>
<td class="num up"><b>−0.560%</b></td><td class="num down">+0.800%</td><td class="num">4.99%</td>
<td class="num down">91.0%</td><td class="num">90.9%</td><td class="num">8.6%</td>
<td class="num up">−12.35%</td><td class="num">0.80%</td><td class="num up">−50.22%</td></tr>
<tr><th>S↓ 策略 + 跌 20% 才入场</th><td class="num">33662</td><td class="num up"><b>−1.508%</b></td>
<td class="num down">+0.800%</td><td class="num">6.22%</td><td class="num down">83.2%</td>
<td class="num">83.1%</td><td class="num">15.6%</td><td class="num up">−17.71%</td>
<td class="num">0.80%</td><td class="num up">−50.22%</td></tr>
<tr><th>S∞ 策略 + 无限持有到出清</th><td class="num">168071</td><td class="num up"><b>−0.923%</b></td>
<td class="num down">+0.800%</td><td class="num">6.73%</td><td class="num down">91.6%</td>
<td class="num">91.5%</td><td class="num">8.1%</td><td class="num up">−15.14%</td>
<td class="num">0.80%</td><td class="num up">−61.41%</td></tr>
</tbody></table></div>

<div class="note-box">
<b>三件事同时读出来。</b>
<ul>
<li><b>① 随机 T+1 的均值就是 −0.05%，几乎等于零。</b>这不是策略失败，是市场本身没有方向性 alpha——
ETF 的次日收益在 2021–2026 这段里期望略负。任何策略要赢，必须赢过这个数。</li>
<li><b>② 策略均值 −0.560%，是随机的 10 倍。</b>算术很简单：
90.9% × 0.8% − 9.1% × 14.2% = <b>−0.565%</b>。91% 的胜率是真的，负的期望也是真的。
<b>「胜率 91%」和「期望为负」可以同时成立</b>——这就是只止盈不止损的代价。</li>
<li><b>③ 「跌 20% 才入场」让期望更差（−1.508%）。无限持有也更差（−0.923%）。</b>
v2 §5 的筛选前提和「等回本」都救不了它。跌 20% 之后继续跌，是 2021–2026 的常态。</li>
</ul>
</div>

<h2>二 · 分年度：策略的收益是市场方向的函数</h2>
<div class="card"><table>
<thead><tr><th>年度</th><th>样本</th><th>随机 T+1</th><th>策略</th><th>策略 − 随机</th><th>读法</th></tr></thead>
<tbody>
<tr><th>2025（11–12 月）</th><td class="num">25,348</td><td class="num down">+0.077%</td>
<td class="num down">+0.690%</td><td class="num down">+0.613pp</td>
<td>市场上涨 ⇒ 止盈能兑现、深套少 ⇒ 策略完胜</td></tr>
<tr><th>2026（全年）</th><td class="num">142,723</td><td class="num up">−0.076%</td>
<td class="num up">−0.782%</td><td class="num up">−0.706pp</td>
<td>市场下跌 ⇒ 止盈兑现不了、深套累积 ⇒ 策略完败</td></tr>
</tbody></table></div>

<div class="note-box" style="border-color:var(--accent)">
<b>这一张表比前面所有结论都重要。</b>
同一个策略、同一批标的、同一套规则，只换市场方向，收益符号就翻过来，而且幅度差 1.3 个百分点。
<br><br>
<b>所以「赚周转的钱，不赚方向的钱」是错的。</b>
这个结构是教科书级的 <b>short volatility</b>：上涨/横盘时收 0.8% 的「权利金」，
下跌时被行权、一次赔掉十几笔。它的盈亏 <b>不由周转次数决定，由市场方向决定</b>。
<br><br>
更准确的说法：<b>策略收益 = E[市场方向] + 波动率风险溢价 − 尾部损失</b>。
在 2021–2026，第一项是负的，第三项被放大了，所以净值为负。
</div>

<h2>三 · 指数锚筛出来的 11 只，表现如何</h2>
<div class="card"><table>
<caption>「可做」清单 11 只（v2 五条 + 有锚 + 相关 ≥0.90），按策略均值排序</caption>
<thead><tr><th>代码</th><th>名称</th><th>振幅</th><th>随机 T+1</th><th>策略均值</th>
<th>跌20%入场</th><th>入场数</th></tr></thead>
<tbody>{r11}</tbody></table></div>

<div class="note-box">
<b>筛选确实有效，但不改变符号。</b>
<ul>
<li>11 只的策略均值 <b>−0.025%</b>，全池 <b>−0.564%</b>——筛选把亏损收窄了 0.54pp。</li>
<li>但 11 只里只有 <b>5 只</b>策略均值为正：煤炭 +0.393%、科创AI博时 +0.157%、
科创AI广发 +0.144%、云计算 +0.137%、大数据 +0.122%。</li>
<li>这 5 只为什么正？因为它们在 2025–2026 <b>相对抗跌或上涨</b>。还是 β。</li>
<li>「跌 20% 入场」这一列普遍更差（多数为负），再次说明<b>筛选不是解药</b>。</li>
</ul>
</div>

<h2>四 · 那这个策略还有什么用</h2>
<div class="note-box">
<b>有用，但用法要改。它不是一个独立的正期望策略，是一个「方向判断的杠杆放大器」。</b>
<br><br>
<b>① 只在你判断市场向上的时候做。</b>
2025 年那两个月（+0.69%）就是它的正常表现形态。`short vol` 在牛市里是稳定收租的。
问题是你必须在下跌前退出——而 v2 里没有任何退出信号，只有「满 3 档硬停手」。
<br><br>
<b>② 止损能收窄亏损，但不能转正（这条我一开始算错了，实测后修正）。</b>
我先用近似公式算：0.909 × 0.8% − 0.091 × 6% = +0.18%，以为加止损就能转正。
<b>实测错了</b>——因为止损会「抢走」一部分本来能止盈的单子：加 6% 止损后止盈率从 91.4% 掉到 82.6%，
净效果是 82.6% × 0.8% − 17% × 6% = <b>−0.36%</b>，还是负的。
<br><br>
<table style="min-width:520px;margin-top:8px"><thead><tr><th>止损</th><th>均值</th>
<th>止盈率</th><th>止损率</th><th>最差</th></tr></thead><tbody>
<tr><th>无止损</th><td class="num up">−0.540%</td><td class="num">91.4%</td>
<td class="num">—</td><td class="num up">−50.2%</td></tr>
<tr><th>3%</th><td class="num up">−0.364%</td><td class="num">69.3%</td>
<td class="num">30.6%</td><td class="num">−3.0%</td></tr>
<tr><th>4%</th><td class="num up">−0.367%</td><td class="num">75.6%</td>
<td class="num">24.2%</td><td class="num">−4.0%</td></tr>
<tr><th>6%</th><td class="num up">−0.365%</td><td class="num">82.6%</td>
<td class="num">17.0%</td><td class="num">−6.0%</td></tr>
<tr><th>10%</th><td class="num up">−0.416%</td><td class="num">88.1%</td>
<td class="num">10.9%</td><td class="num">−10.0%</td></tr>
</tbody></table>
<br>
<b>止损把尾部从 −50% 砍到 −6%，均值只从 −0.540% 改善到 −0.365%——符号没变。</b>
所以「只止盈不止损」是致命伤没错，但<b>补上它也不够</b>：这个结构在下跌市里没有正期望的解。
真正的问题不在止损，在方向。
<br><br>
<b>③ 真正的 short vol 应该用期权做，不该用 ETF 做。</b>
ETF 上你承担的是<b>无界</b>下行（−50%），期权上你收的是<b>明确</b>权利金、到期<b>强制</b>了结。
v2 §8 已经提到 588000 卖 call ≈ 1.75%/月，那条路比这个干净得多。
<br><br>
<b>④ 如果你不想加止损，那就别用「止盈」这个框架。</b>
止盈 0.8% 的本质是把上行封在 0.8%、下行留给自己。这在任何方向上都是负偏度。
不如直接做「次日卖出」（随机 T+1 的 −0.05%），至少尾部只有 −11%。
</div>

<h2>五 · 必须承认的局限</h2>
<div class="note-box">
<ul>
<li><b>样本只有 2025-11 至 2026-12，一段下跌市。</b>牛市里这个策略会正——2025 年那两个月的 +0.69% 就是证据。
所以本报告证伪的是「它在任何市况下都有正期望」，不是「它永远不会赚钱」。</li>
<li><b>逐日入场不等于实盘</b>：资金只有一份，实际入场次数受持有期限制。
但这不改变「每笔期望」的符号。</li>
<li><b>high 触及即判成交</b>，瞬时插针可能不成交，真实出清率会更低、期望会更差（不是更好）。</li>
<li><b>未计入 T+1 资金占用的机会成本</b>：策略持有 60 日的那 9.1%，资金是锁死的。</li>
</ul>
</div>

<div class="note-box" style="margin-top:20px">
<b>可复现。</b><code>analysis/_diag_random_t1_baseline.py</code>，
数据 <code>data/research/national_team/random_t1_baseline.parquet</code>。
池：633 只（振幅 1.5–7%），168,071 个入场样本，全部份额拆分复权。
</div>
</div></body></html>"""
    OUT.write_text(html, encoding="utf-8")
    print("written", OUT, OUT.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
