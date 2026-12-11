"""生成「自审 + 5 年指数重做」报告。"""
from __future__ import annotations

import pandas as pd
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "data" / "research" / "national_team"
OUT = ROOT / "docs" / "structural-edge" / "audit-and-5y-verdict-20261211.html"

CSS = """
:root{--bg:#fbfbf9;--card:#fff;--ink:#1b1f24;--mut:#6b7280;--line:#e6e3dc;--accent:#8a5a2b;
--up:#c0392b;--down:#0a7d4f;--soft:#f5f2ea;--warn:#b8860b}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--card:#1b1e22;--ink:#e8e6e1;--mut:#9aa0a6;
--line:#2c3036;--accent:#d3a46a;--up:#e06c5f;--down:#4fbf8f;--soft:#23262b;--warn:#d9a441}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;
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
.ok{color:var(--down)}.bad{color:var(--up)}
"""


def main() -> None:
    y = pd.read_parquet(RES / "index_random_t1_yearly.parquet")

    yrows = ""
    for yr, r in y.iterrows():
        diff = r["差pp"]
        yrows += (
            f'<tr><th>{int(yr)}</th><td class="num">{int(r["n"]):,}</td>'
            f'<td class="num">{r["持有天"]:.2f}</td>'
            f'<td class="num {"down" if r["市场%"]>0 else "up"}">{r["市场%"]:+.1f}%</td>'
            f'<td class="num {"down" if r["随机%"]>0 else "up"}">{r["随机%"]:+.3f}%</td>'
            f'<td class="num {"down" if r["策略%"]>0 else "up"}"><b>{r["策略%"]:+.3f}%</b></td>'
            f'<td class="num {"down" if diff>0 else "up"}">{diff:+.3f}pp</td></tr>'
        )

    html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>自审与 5 年重做</title><style>{CSS}</style></head><body><div class="wrap">
<h1>自审：8 个 bug，和换数据集之后的答案</h1>
<div class="sub">323 个指数 · 2021-01 ~ 2026-12 · 452,498 个入场样本 · 扣双边万1 · 全部复权</div>

<div class="note-box" style="border-color:var(--accent)">
<b>结论先放这里：策略在任何市况下都不优于随机 T+1。</b>
上涨年打平甚至略差（+0.018% vs +0.061%），下跌年亏 14 倍（−0.862% vs −0.076%）。
只有市场暴涨的 2025 年（+23.7%）明显占优——那不是策略的功劳，是 β 的。
<br><br>
<b>而我前几轮说的「11 只可做」是样本内偏差的产物</b>：用 2021–2026 的锚选标的、
又在 2025–2026 上测表现，两段重叠。做了真正的样本外检验后，
按历史表现选标的<b>在样本外无效</b>（相关系数只有 +0.282，选得越严反而略差）。
</div>

<h2>一 · 8 个 bug（前 4 个影响结论，后 4 个影响可信度）</h2>
<div class="card"><table>
<thead><tr><th style="width:36px">#</th><th style="width:26%">问题</th><th>性质</th><th style="width:20%">影响</th></tr></thead>
<tbody>
<tr><td class="num">1</td><th>拆分阈值 0.15 误判 20% 涨停</th>
<td><b>计算错误，最严重。</b>科创/创业板 ETF 涨跌停是 20%，我用 `|chg|&gt;15%` 判拆分，
结果 <b>2026-11-27（国常会）99 只 ETF 的 +20% 涨停被当成拆分</b>，复权时把涨幅抹成 0.0000%。
分布是干净的：真拆分 75 个（−45%~−75%），假阳性 112 个（+15%~+25%），中间 −45%~−15% 全空。</td>
<td>阈值改 0.30。全局影响小（只有一天），但 588200 的振幅从 4.48% 修正到 3.78%，
与指数的相关性从 0.478 恢复到 0.99。</td></tr>

<tr><td class="num">2</td><th>池子不一致：633 vs 860</th>
<td><b>口径错误。</b>基线用 633 只（排除了宽基），止损验证临时脚本用 860 只（只按振幅筛、没排宽基）。
两者<b>不在同一个池上</b>，−0.540% 与 −0.364% 严格说不可比。</td>
<td>止损那张表的方向仍成立（都是负），但绝对值要打折看。</td></tr>

<tr><td class="num">3</td><th>持有期不可比</th>
<td><b>逻辑漏洞。</b>随机 T+1 持有 1 天，策略平均持有 9.78 天（中位 2 天）。
直接比「每笔期望」是拿 1 天比 10 天。</td>
<td>改用「每持有日收益」：随机 −0.0058%/天，策略 <b>−0.0424%/天</b>，差 7.3 倍。
结论同向，但这是唯一正确的比法。</td></tr>

<tr><td class="num">4</td><th>样本内选择偏差</th>
<td><b>逻辑漏洞，最隐蔽。</b>「可做 11 只」是用 2021–2026 的指数锚选出来的，
又在 2025–2026 的 ETF 数据上测策略均值——两段完全重叠。
那个 −0.025%（vs 全池 −0.564%）看着像「筛选有效」，其实是<b>在答案里选答案</b>。</td>
<td>真正的样本外检验：2021–2024 选、2025–2026 测，结果见 §3。<b>筛选在样本外失效。</b></td></tr>

<tr><td class="num">5</td><th>2025 年只有 2 个月</th>
<td><b>证据强度不足。</b>ETF 版说「2025 上涨市策略 +0.690%」，
但 2025 年只覆盖 11-04 至 12-31，约 40 个交易日、25,348 个样本，
与 2026 年的 142,723 个样本差 5.6 倍。</td>
<td>5 年指数版补上了：2025 全年 +0.449%，确实唯一为正，但 2021(+3.9%)、2024(+9.7%)
这两个上涨年策略仍是负的。</td></tr>

<tr><td class="num">6</td><th>没扣交易成本</th>
<td><b>口径不完整。</b>万0.5 双边 0.01% 也要扣，否则和「零成本理想策略」没区别。</td>
<td>已扣。影响约 0.01pp，不改变符号。</td></tr>

<tr><td class="num">7</td><th>重叠样本高估显著性</th>
<td><b>统计问题。</b>逐日入场、每笔持有 1–60 天，相邻样本高度重叠。
168,071 个样本不是 168,071 个独立观测，任何「显著」都不可信。</td>
<td>本报告不再使用 p 值，只报点估计与年度一致性。</td></tr>

<tr><td class="num">8</td><th>用近似公式代替模拟</th>
<td><b>推理漏洞。</b>我算「加 6% 止损 → 0.909×0.8% − 0.091×6% = +0.18%，转正」，
但没考虑止损会<b>抢掉</b>本来能止盈的单子。实测止盈率从 91.4% 掉到 82.6%，仍是 −0.365%。</td>
<td>已在上一份报告修正。<b>凡「加 X 就转正」的近似，必须实跑。</b></td></tr>
</tbody></table></div>

<h2>二 · 换 5 年数据集之后：分年度看符号</h2>
<div class="card"><table>
<caption>323 个指数（振幅 1.5–7%，排除债券货币），452,498 个入场样本，扣双边万1</caption>
<thead><tr><th>年度</th><th>样本</th><th>平均持有天</th><th>市场涨跌</th><th>随机 T+1</th>
<th>策略</th><th>策略 − 随机</th></tr></thead>
<tbody>{yrows}</tbody></table></div>

<div class="note-box" style="border-color:var(--accent)">
<b>把年份按市场方向分组，答案就出来了。</b>
<br><br>
<b>上涨年（2021 +3.9%、2024 +9.7%、2025 +23.7%）：</b>
随机 +0.061%，策略 +0.018% —— <b>策略还略差 0.043pp</b>。
只有 2025 那种 +23.7% 的暴涨年，策略才明显占优（+0.449% vs +0.128%）。
<br><br>
<b>下跌年（2022 −21.6%、2023 −9.4%、2026 −14.5%）：</b>
随机 −0.076%，策略 <b>−0.862%</b> —— <b>差 0.786pp，是随机的 11 倍</b>。
<br><br>
<b>所以「策略在上涨市赚钱」这个说法也不准确。</b>
准确的说法是：<b>策略在暴涨市赚小钱，在其他所有市况下亏钱</b>。
它不是一个「等待合适市况」的策略，是一个「只有极端顺风才不被自己的结构性负偏度吃掉」的策略。
</div>

<h2>三 · 样本外检验：按历史表现选标的，到底有没有用</h2>
<div class="card"><table>
<thead><tr><th>选择方式</th><th>标的数</th><th>2025–2026 策略均值</th></tr></thead>
<tbody>
<tr><th>不做任何选择（全池）</th><td class="num">323</td><td class="num up">−0.158%</td></tr>
<tr><th>按 2021–2024 表现取前 50%</th><td class="num">162</td><td class="num up">−0.048%</td></tr>
<tr><th>按 2021–2024 表现取前 30%</th><td class="num">97</td><td class="num up">−0.059%</td></tr>
<tr><th>按 2021–2024 表现取前 20%</th><td class="num">65</td><td class="num up">−0.062%</td></tr>
</tbody></table></div>

<div class="note-box">
<b>样本内/样本外相关系数只有 +0.282。</b>
选前 50% 能改善到 −0.048%（相对全池 −0.158% 是好了一些），但<b>选得更严反而变差</b>
（前 30% −0.059%、前 20% −0.062%）。
<br><br>
这说明：<b>「这只标的过去做 T 赚不赚钱」几乎不能预测「它未来赚不赚钱」。</b>
我上一轮那 11 只「绝对有锚」的标的，本质是样本内挑出来的赢家。
它们 2025–2026 的正收益（煤炭 +0.393% 等）是<b>事后看到的</b>，不是事前能筛出来的。
<br><br>
这也是为什么「指数锚」这套东西必须降级：它能描述「哪些行业跌下去有基本面接」，
但它<b>不能</b>预测「这只 ETF 做 0.8% 止盈能不能赚钱」——那是两个完全不同的问题。
</div>

<h2>四 · 结论反复的根源，和更高明的做法</h2>
<div class="note-box">
<b>根源：我用 13 个月的数据回答一个需要 5 年才能回答的问题。</b>
<br><br>
ETF 日线只有 2025-11 ~ 2026-12，而且整段是下跌市。在这段窗口里问「策略有没有正期望」，
答案永远是负的——而且我在窗口内每换一个口径（60 日上限 / 跌20%入场 / 止损 / 指数锚筛选），
结论就在「负得多」和「负得少」之间弹，看起来像反复，其实是同一个结论被不同口径放大缩小。
<br><br>
<b>更高明的做法不是继续调口径，是换数据集。三条：</b>
<br><br>
<b>① 换有足够时间跨度的数据。</b>
13 个月只有一个 regime，5 年指数跨 6 个年度、3 涨 3 跌，才能看出「符号由什么决定」。
这一换，答案立刻从「策略亏」变成「策略的符号 = 市场方向」，这是两个不同层级的结论。
<br><br>
<b>② 做样本外分割，而不是在样本内挑赢家。</b>
「11 只可做」和「样本外前 20% 反而更差」是同一件事的两面：
前者是我在答案里选答案，后者是答案告诉我选不出来。任何「筛选有效」的结论，
必须有一个时间上不重叠的验证段。
<br><br>
<b>③ 用可比的单位，不用可比的数字。</b>
「每笔期望」不可比（1 天 vs 10 天），「每持有日收益」才可比。
同理，「胜率 91%」不可比（它只描述已实现的那些，不描述尾部），
「期望 + 尾部」才完整。
<br><br>
<b>还有一条元规则：</b>判据要在看结果之前定死。
我这一轮至少改了三次阈值（振幅 1.5/7、目标 0.8%、止损 3–10%），
每次改完都「发现」新结论——那是拟合，不是发现。
</div>

<h2>五 · 那到底还剩什么</h2>
<div class="note-box">
<b>三件事是真的，其余都要降级。</b>
<br><br>
<b>① 佣金万0.5 是真的成本优势，但它只在「已经有正期望」的前提下有价值。</b>
它把成本从 0.05% 降到 0.01%，但策略的期望是 −0.42%/笔。省 0.04% 救不了 −0.42%。
成本优势是<b>乘数</b>，不是<b>加数</b>——乘在 0 上还是 0。
<br><br>
<b>② 「只止盈不止损」的结构性负偏度是真的。</b>
91% 胜率 + 负期望，这个组合本身就是一个结论：<b>胜率在这套结构里没有信息量</b>。
v2 那句话（「胜率恒 100%，不用看胜率」）在这一点上完全正确，只是它没意识到
<b>不看胜率之后，剩下的那个数（期望）是负的</b>。
<br><br>
<b>③ 「跌 20% 后有没有基本面接」是真的，但它回答的不是这个问题。</b>
指数锚能描述行业的中期回归特征（通信/算力有、有色/白酒没有），
对<b>选行业做中期配置</b>有用；对<b>选标的做 0.8% 止盈</b>没有预测力（样本外相关 +0.282）。
这两个用途被我混为一谈了。
<br><br>
<b>如果还要往下走，唯一诚实的路是前向登记</b>：
定一个明确的入场条件（不是「跌 20%」，那已经被证伪），
在真实成交里跑 60 个交易日，用<b>样本外</b>的结果说话。
回测已经挖不出新东西了——同一段数据我已经换了七种口径。
</div>

<div class="note-box" style="margin-top:20px">
<b>可复现。</b>5 年指数版 <code>analysis/_diag_random_t1_index5y.py</code>，
数据 <code>index_random_t1_5y.parquet</code> / <code>index_random_t1_yearly.parquet</code>。
拆分阈值修正见三个脚本的 <code>np.abs(chg) &gt; 0.30</code>。
</div>
</div></body></html>"""
    OUT.write_text(html, encoding="utf-8")
    print("written", OUT, OUT.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
