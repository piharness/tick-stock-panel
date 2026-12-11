"""生成证伪报告 HTML。数据全部来自本轮 analysis/_diag_national_team_p*.py 的实测输出。"""
from __future__ import annotations

import html
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "falsify-national-team-20261211.html"
RES = ROOT / "data" / "research" / "national_team"


def svg_bars(pairs: list[tuple[str, float, str]], width: int = 900, bar_h: int = 22,
             vmax: float | None = None, zero_x: int = 132) -> str:
    """横向条形图：pairs = [(label, value_pp, color_class)]。
    vmax 必须由调用方统一传入，否则两张对比图的条形长度不可比。"""
    n = len(pairs)
    h = n * (bar_h + 8) + 10
    vmax = vmax or max(abs(v) for _, v, _ in pairs) or 1
    scale = (width - zero_x - 64) / vmax
    rows = []
    for i, (lab, v, cls) in enumerate(pairs):
        y = i * (bar_h + 8) + 5
        w = abs(v) * scale
        x = zero_x if v >= 0 else zero_x - w
        rows.append(
            f'<text x="0" y="{y+bar_h*0.72:.0f}" font-size="11.5" fill="var(--mut)">{html.escape(lab)}</text>'
            f'<rect x="{x:.1f}" y="{y}" width="{max(w,0.5):.1f}" height="{bar_h}" rx="3" fill="var(--{cls})" opacity="0.82"/>'
            f'<text x="{x + w + 6 if v >= 0 else x - 6:.1f}" y="{y+bar_h*0.72:.0f}" font-size="11.5" '
            f'text-anchor="{"start" if v >= 0 else "end"}" fill="var(--ink)" '
            f'font-variant-numeric="tabular-nums">{v:+.1f}</text>'
        )
    return (f'<svg viewBox="0 0 {width} {h}" style="height:{h}px;width:100%">'
            f'<line x1="{zero_x}" y1="0" x2="{zero_x}" y2="{h}" stroke="var(--line)" stroke-width="1"/>'
            + "".join(rows) + "</svg>")


def svg_line(series: list[tuple[str, float]], width: int = 900, height: int = 220,
             ylab: str = "", ymin: float | None = None, ymax: float | None = None) -> str:
    xs = list(range(len(series)))
    vals = [v for _, v in series]
    lo = min(vals) if ymin is None else ymin
    hi = max(vals) if ymax is None else ymax
    pad = (hi - lo) * 0.12 or 1
    lo -= pad
    hi += pad
    L, R, T, B = 44, 16, 12, 30
    w, h = width - L - R, height - T - B

    def X(i): return L + (i / max(len(series) - 1, 1)) * w
    def Y(v): return T + (1 - (v - lo) / (hi - lo)) * h

    pts = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in zip(xs, vals))
    ticks = []
    for k in range(4):
        v = lo + (hi - lo) * k / 3
        ticks.append(f'<line x1="{L}" y1="{Y(v):.1f}" x2="{L+w}" y2="{Y(v):.1f}" stroke="var(--line)" stroke-width="0.6"/>'
                     f'<text x="{L-6}" y="{Y(v)+4:.1f}" font-size="10.5" text-anchor="end" fill="var(--mut)">{v:.1f}</text>')
    labels = []
    step = max(len(series) // 7, 1)
    for i in range(0, len(series), step):
        labels.append(f'<text x="{X(i):.1f}" y="{height-8}" font-size="10.5" text-anchor="middle" '
                      f'fill="var(--mut)">{html.escape(series[i][0])}</text>')
    return (f'<svg viewBox="0 0 {width} {height}" style="height:{height}px;width:100%">'
            + "".join(ticks)
            + f'<polyline points="{pts}" fill="none" stroke="var(--accent)" stroke-width="1.8"/>'
            + "".join(labels)
            + (f'<text x="{L}" y="10" font-size="11" fill="var(--mut)">{html.escape(ylab)}</text>' if ylab else "")
            + "</svg>")


def build() -> str:
    # ---------- 数据 ----------
    liq = pd.read_parquet(RES / "liquidity_daily.parquet")
    liq["date"] = pd.to_datetime(liq["date"])
    liq["ym"] = liq.date.dt.to_period("M")
    small_by_month = liq.groupby("ym").small_amt_share.mean().round(2)
    small_series = [(str(k)[2:], float(v)) for k, v in small_by_month.items()]

    # 2015 vs 2026 行业超额
    ind15 = [("银行-股份制", 15.68, "up"), ("证券", 14.45, "up"), ("贵金属", 12.05, "up"),
             ("乘用车", 8.76, "up"), ("高速公路", 7.40, "up"), ("中药", 6.27, "up")]
    ind26 = [("银行-股份制", 6.12, "up"), ("生猪养殖", 5.98, "up"), ("畜禽饲料", 4.60, "up"),
             ("水电", 4.53, "up"), ("航运", 4.44, "up"), ("城商行", 4.21, "up")]

    css = """
:root{--bg:#fbfbf9;--card:#fff;--ink:#1b1f24;--mut:#6b7280;--line:#e6e3dc;--accent:#8a5a2b;
--up:#c0392b;--down:#0a7d4f;--soft:#f5f2ea;--warn:#b8860b}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--card:#1b1e22;--ink:#e8e6e1;--mut:#9aa0a6;
--line:#2c3036;--accent:#d3a46a;--up:#e06c5f;--down:#4fbf8f;--soft:#23262b;--warn:#d9a441}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.68 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;
padding:40px 20px 70px}
.wrap{max-width:1000px;margin:0 auto}
h1{font-size:23px;margin:0 0 6px;letter-spacing:.2px}
h2{font-size:15.5px;margin:34px 0 10px;padding-left:10px;border-left:3px solid var(--accent);
letter-spacing:.3px}
h3{font-size:13.5px;margin:20px 0 8px;color:var(--mut);font-weight:600;letter-spacing:.3px}
.sub{color:var(--mut);font-size:13px;margin-bottom:22px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden;
margin-bottom:16px}
table{width:100%;border-collapse:collapse;font-size:13px}
caption{text-align:left;padding:13px 16px 9px;font-size:12.5px;font-weight:600;color:var(--accent);
letter-spacing:.4px}
th,td{padding:7px 12px;border-top:1px solid var(--line);vertical-align:top;text-align:left}
thead th{background:var(--soft);font-size:12px;letter-spacing:.3px;border-top:none;font-weight:600}
tbody th{font-weight:400;color:var(--mut)}
td.num{font-variant-numeric:tabular-nums;font-weight:500}
.up{color:var(--up)}.down{color:var(--down)}.warn{color:var(--warn)}
.chart{padding:8px 16px 14px}
.note-box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:15px 18px;
font-size:12.8px;color:var(--mut);margin-bottom:16px}
.note-box b{color:var(--ink);font-weight:600}
.note-box ul{margin:8px 0 0 18px;padding:0}
.note-box li{margin:5px 0}
.verdict{display:inline-block;padding:1px 7px;border-radius:4px;font-size:11.5px;font-weight:600;
letter-spacing:.3px}
.v-f{background:rgba(192,57,43,.12);color:var(--up)}
.v-s{background:rgba(10,125,79,.12);color:var(--down)}
.v-u{background:rgba(184,134,11,.14);color:var(--warn)}
code{background:var(--soft);padding:1px 5px;border-radius:3px;font-size:12px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media(max-width:760px){.two{grid-template-columns:1fr}}
"""

    def card(title: str, inner: str) -> str:
        return f'<div class="card"><table><caption>{title}</caption>{inner}</table></div>'

    # ---------- 总表 ----------
    rows = [
        ("F1", "「2015/2024 都不在样本内，只能机制推断」", "v-f", "错。个股日线 2005–2026 完整（22 年 / 263 个月 / 5000+ 只），2015 完全在样本内，且能测出证金入市首日的行业痕迹。仅 ETF 日线与龙虎榜受限于 2025-11。"),
        ("F2", "「跌&gt;1% 日 ETF 量比 1.05×、涨&gt;1% 日 1.15× ⇒ 大跌日不放大」", "v-f", "不成立。复现得 1.076 vs 1.138，置换检验 <b>p=0.48</b>；跌&gt;3% 日量比 1.55×（2026-07-17 达 2.02×）；改用「ETF 成交额占全市场比重」后方向<b>反转</b>：跌日 1.133 vs 涨日 1.021（p=0.052）。"),
        ("F3", "「ETF 申赎不留成交痕迹 ⇒ 托底不可观测」", "v-f", "半错。痕迹存在，只是被篮子稀释。2015-07-06 银行超额 +15.7pp、券商 +14.5pp（行业 std 3.56pp）；2026-11-20 银行 +6.1pp 居首、城商行 +4.2、农商行 +3.9（std 1.54pp）。形态同构，强度衰减 2.3 倍 ≈ 300 只篮子 vs 8 只银行股。"),
        ("F4", "「2015 年龙虎榜看得见谁买了什么」", "v-f", "本地不可验证，且概念混淆。龙虎榜 2025-11 才有；2015 的「可见」是结果形态（07-09/10/13 中位 +10.00%、涨停 1033–1233 家、停牌 700+ 只），是涨跌停与停牌机制的产物，不是过程可归因。"),
        ("F5", "「2024+ 的托底痕迹比 2015 弱」", "v-f", "方向对但归因错。跌日大市值抗跌 +0.79pp、涨日落后 −0.62pp，<b>不对称度 +0.167pp，95%CI [−0.163, +0.511]</b>；2015 为 −0.160pp，CI [−0.910, +0.563]。两个时代都跨 0 ⇒ 跌日抗跌可由 beta 完全解释，没有可检测的单向买盘。"),
        ("F6", "「托底 / 不过快涨 / 不缩量 是互斥三角」", "v-f", "三角不存在。263 个月里「低波动 × 高换手」共 <b>34 个月</b>，独立假设期望 29.2——比独立还略多。但这些月份月度中位 −1.72%、正收益仅 35%：能共存，共存的形态是阴跌，不是慢牛。"),
        ("F7", "「缩量是政策失效的第一个证据」", "v-f", "反向。换手环比 −20% 后次月中位 −1.95%（正收益 30%）；环比 +20% 后次月 <b>−4.26%</b>（正收益 26%）。放量后跌得更多。"),
        ("F8", "「分红+回购&gt;融资 是唯一不可伪装的慢牛指标」", "v-s", "判据可测，但<b>不充分</b>。2024 年报净融资 +1.49 万亿 → 2025 年报 <b>−0.22 万亿（已转净偿还）</b>，同期沪深300 −13%。且本地仅 2024/2025 两个年报观测，做不出趋势。"),
        ("S1", "「ETF 申赎不产生二级成交额」", "v-s", "机制正确——申赎在一级市场。但推论错：汇金可在二级直接买，套利商对冲也留成交，一级申购还会把买盘传导到成分股。"),
        ("S2", "「工具越窄越像产业基金」", "v-u", "逻辑成立，本地无法验证。2024 年的 ETF 结构变化不在样本内；2025-11 之后反而<b>宽基在加速</b>（日均成交 591→1053 亿，1.78×；行业 1408→1739 亿，1.23×）。"),
        ("S3", "「缩量时小市值流动性被抽干、指数掩盖个股」", "v-f", "方向反了。缩量日小盘成交额占比 13.56%，<b>高于</b>放量日 12.37%；指数掩盖（沪深300 − 全市场中位）缩量日 +0.089pp，放量日 +0.317pp。放量才是小盘被抽干的时候。"),
        ("S4", "「小市值流动性在抽干」", "v-s", "观察对，机制错。小盘成交额占比 17.9%(2025-11) → 8.8%(2026-06) → 12.5%(2026-12)，是结构性迁移（被动化），与短期量能无关。"),
    ]
    body = "".join(
        f'<tr><td class="num" style="width:44px">{k}</td><td style="width:34%">{q}</td>'
        f'<td style="width:74px"><span class="verdict {c}">{"证伪" if c=="v-f" else ("支持" if c=="v-s" else "待定")}</span></td>'
        f'<td>{v}</td></tr>'
        for k, q, c, v in rows
    )
    summary = card("证伪总表 · 12 条命题的检验结果", f"<thead><tr><th>#</th><th>原命题</th><th>判定</th><th>证据</th></tr></thead><tbody>{body}</tbody>")

    # ---------- F2 ----------
    f2 = card("F2 · ETF 量比：三种口径给出三个结论", """
<thead><tr><th>口径</th><th>跌&gt;1% 日</th><th>涨&gt;1% 日</th><th>差 / 显著性</th><th>结论</th></tr></thead>
<tbody>
<tr><th>ETF 自身量比 · 中位</th><td class="num">1.076 (n=41)</td><td class="num">1.138 (n=42)</td>
<td class="num">−0.061 · 置换 p=0.48</td><td>不显著，等于噪声</td></tr>
<tr><th>ETF 自身量比 · 均值</th><td class="num">1.131</td><td class="num">1.199</td>
<td class="num">−0.068</td><td>同上</td></tr>
<tr><th>ETF 自身量比 · p90</th><td class="num">1.495</td><td class="num">1.798</td>
<td class="num">尾部反而涨日更高</td><td>中位数掩盖了结构</td></tr>
<tr><th>仅跌&gt;3% 的 3 天</th><td class="num">1.545</td><td class="num">—</td>
<td class="num">最大 2.019（2026-07-17）</td><td class="up">极端日明确放大</td></tr>
<tr><th>ETF 成交额 / 全市场成交额</th><td class="num">1.133</td><td class="num">1.021</td>
<td class="num">+0.112 · p=0.052</td><td class="up">方向反转：跌日才放大</td></tr>
</tbody>""")

    f2_note = """<div class="note-box"><b>为什么中位数会骗人。</b>
ETF 成交额占全市场比重在样本期内从 0.46% 升到 6.37%，<b>年化漂移 +1.65pp</b>。
「ETF 成交额 / 自己 20 日均量」这个分母被全市场缩量污染：市场整体在缩量时，
ETF 量比 1.05 其实已经是逆势放量。换成占全市场比重（去掉市场整体量能），
跌日 1.133 &gt; 涨日 1.021，方向直接反过来。
<br><br>另外，托底是<b>尾部事件</b>。用中位数比较「所有跌&gt;1% 的日子」，等于把
2026-07-17 那种 2.02× 的极端日稀释进 41 个样本里。只看跌&gt;3% 的 3 天，量比 1.545。</div>"""

    # ---------- F3 ----------
    f3 = f"""<div class="card">
<caption>F3 · 同一套「行业超额收益」指标，两个时代都能算</caption>
<div class="chart"><div style="font-size:12.5px;color:var(--mut);margin-bottom:4px">
2015-07-06（证金入市首个交易日）· 全市场中位 −8.44% · 行业超额 std = 3.56pp</div>
{svg_bars(ind15, vmax=15.68)}</div>
<div class="chart"><div style="font-size:12.5px;color:var(--mut);margin:10px 0 4px">
2026-11-20（样本内最像托底的一天）· 全市场中位 −5.08% · 行业超额 std = 1.54pp · 两图同一比例尺</div>
{svg_bars(ind26, vmax=15.68)}</div>
</div>"""

    f3_note = """<div class="note-box"><b>形态同构，强度衰减 2.3 倍。</b>
两个时代都是银行领跑、防御性行业（高速/中药 vs 养殖/水电/港口）跟上。
区别只在幅度：2015 银行 +15.7pp，2026 银行 +6.1pp；行业超额 std 3.56 → 1.54pp。
<br><br>这个衰减量级恰好对应<b>篮子宽度</b>：证金 2015 年直接买 8 只股份制银行，
买盘全部落在 8 个标的上；2026 年买沪深300 ETF，同样一笔钱摊到 300 只成分股，
银行权重约 13%，落在银行上的边际买盘自然小一个量级。
<br><br>所以不是「痕迹消失」，是<b>痕迹被稀释到接近噪声</b>。这是可计算的衰减，不是不可观测。</div>"""

    # ---------- F5 ----------
    f5 = card("F5 · 但「托底」本身测不出来：对称性检验", """
<thead><tr><th>时期</th><th>跌日 大−小 中位差</th><th>涨日 大−小 中位差</th><th>不对称度</th><th>95% CI</th><th>p(asym≤0)</th></tr></thead>
<tbody>
<tr><th>2015 股灾窗口</th><td class="num">+0.910pp</td><td class="num">−1.071pp</td>
<td class="num">−0.160pp</td><td class="num">[−0.910, +0.563]</td><td class="num">0.658</td></tr>
<tr><th>2025-11 ~ 2026-12</th><td class="num">+0.787pp</td><td class="num">−0.620pp</td>
<td class="num">+0.167pp</td><td class="num">[−0.163, +0.511]</td><td class="num">0.168</td></tr>
</tbody>""")

    f5_note = """<div class="note-box"><b>这一步推翻了我自己的初步读法。</b>
看到「跌日大市值抗跌 +0.79pp」很容易下结论说「找到托底痕迹了」。
但涨日是 −0.62pp，<b>幅度几乎对称</b>。对称意味着这只是大市值股票天然低 beta 的
机械结果——跌得少、涨得也少，跟有没有人买无关。
<br><br>托底的正确判据是<b>不对称</b>：跌日抗跌，而涨日不落后（或落后更少）。
实测两个时代的不对称度都跨 0。所以：<b>个股横截面上没有可检测的单向买盘</b>，
2015 和 2026 都没有。这不是「ETF 时代痕迹消失」，是「两个时代都测不出痕迹」。</div>"""

    # ---------- F6 ----------
    f6 = card("F6 · 「不可能三角」在 263 个月里不成立", """
<thead><tr><th>波动（月内中位收益 std）</th><th>低换手</th><th>中换手</th><th>高换手</th></tr></thead>
<tbody>
<tr><th>低波动</th><td class="num">19</td><td class="num">35</td><td class="num up">34</td></tr>
<tr><th>中波动</th><td class="num">35</td><td class="num">32</td><td class="num">20</td></tr>
<tr><th>高波动</th><td class="num">34</td><td class="num">20</td><td class="num">34</td></tr>
</tbody>""")

    f6_note = """<div class="note-box"><b>「低波动 + 高换手」= 34 个月，独立假设下期望 29.2。</b>
两者不但能共存，还比独立还略多一点。所以「压波动必然压换手」不是约束边界，是错的。
<br><br>但这些月份的月度中位收益 <b>−1.72%</b>，正收益比例只有 <b>35%</b>。
换成你第五节的会计语言：高换手磨出来的不是慢牛，是<b>慢熊</b>——成交量在，价格重心在往下。
这反过来支持了「净回报为负时，换手只是加速摩擦」。<br><br>
三角里真正硬的那条不是「不缩量」，是<b>「不过快上涨」</b>：低波动高换手的 34 个月里，
只有 35% 是正收益，说明压住上涨这一条从未被放弃过。</div>"""

    # ---------- F7 ----------
    f7 = card("F7 · 缩量之后不是失效，放量之后才是", """
<thead><tr><th>触发条件</th><th>样本</th><th>次月中位收益</th><th>次月正收益比例</th></tr></thead>
<tbody>
<tr><th>换手环比 &lt; −20%（缩量）</th><td class="num">69</td><td class="num">−1.95%</td><td class="num">30%</td></tr>
<tr><th>换手环比 &gt; +20%（放量）</th><td class="num">76</td><td class="num down">−4.26%</td><td class="num">26%</td></tr>
<tr><th>全样本</th><td class="num">262</td><td class="num">−2.83%</td><td class="num">—</td></tr>
</tbody>""")

    f7_note = """<div class="note-box">放量之后跌得<b>更多</b>（−4.26% vs −1.95%）。
「缩量是政策失效的第一个证据」在 2005–2026 的月度数据上得不到支持——
缩量之后的表现反而好于放量之后。
<br><br>注意口径：这里用全市场中位收益，A 股等权口径长期月度中位为负（−2.83%），
所以绝对数字不必当真，有意义的是<b>两者的差</b>。</div>"""

    # ---------- F8 ----------
    f8 = card("F8 · 会计判据：2025 年已经「达标」，市场却跌了", """
<thead><tr><th>年报</th><th>分红+利息支出</th><th>筹资活动净额</th><th>经营现金流</th><th>归母净利润</th></tr></thead>
<tbody>
<tr><th>2024</th><td class="num">4.32 万亿</td><td class="num up">+1.49 万亿（净融入）</td><td class="num">11.14 万亿</td><td class="num">5.30 万亿</td></tr>
<tr><th>2025</th><td class="num">4.33 万亿</td><td class="num down">−0.22 万亿（净偿还）</td><td class="num">20.04 万亿</td><td class="num">5.43 万亿</td></tr>
</tbody>""")

    f8_note = """<div class="note-box"><b>按你的判据，2025 年已经满足「分红+回购 &gt; 融资」。</b>
筹资活动净额从 +1.49 万亿转成 −0.22 万亿。但 2025-11 至 2026-12 沪深300 从 4618 跌到 4017（−13%）。
<br><br>两个保留：① 只有 2 个年报观测，做不出趋势；② 筹资净额含借款/还款，
不等于股权融资减回购，分红项也含利息支出。所以这<b>不是</b>推翻判据，
而是说明它是<b>必要条件而非充分条件</b>——会计条件改善的当年，市场可以照样跌。</div>"""

    # ---------- S3/S4 ----------
    s34 = f"""<div class="card">
<caption>S3/S4 · 小盘流动性：方向与你的描述相反，但「在抽干」这件事是真的</caption>
<div class="chart">
<div style="font-size:12.5px;color:var(--mut);margin-bottom:4px">小盘（市值后 50%）成交额占全市场比重，月度均值 %</div>
{svg_line(small_series, ylab="%")}
</div>
<table><thead><tr><th>量能状态</th><th>n</th><th>小盘成交额占比</th><th>大−小 中位差</th><th>指数掩盖（沪深300 − 全市场中位）</th></tr></thead>
<tbody>
<tr><th>缩量（&lt;0.85×）</th><td class="num">51</td><td class="num up">13.56%</td><td class="num">+0.021pp</td><td class="num">+0.089pp</td></tr>
<tr><th>常态（0.95~1.05×）</th><td class="num">64</td><td class="num">13.18%</td><td class="num">+0.063pp</td><td class="num">+0.259pp</td></tr>
<tr><th>放量（&gt;1.15×）</th><td class="num">47</td><td class="num down">12.37%</td><td class="num">+0.130pp</td><td class="num down">+0.317pp</td></tr>
</tbody></table></div>"""

    s34_note = """<div class="note-box"><b>缩量时小盘占比反而最高（13.56% vs 12.37%），指数掩盖反而最小（+0.089 vs +0.317pp）。</b>
「缩量 → 小盘被抽干 → 指数掩盖个股」这条链条在 269 个交易日里不成立，方向是反的。
<br><br>但「小盘流动性在抽干」这件事本身是真的：占比从 2025-11 的 17.9% 掉到
2026-06 的 8.8%，再回到 12.5%。这是<b>结构性迁移</b>（交易向 ETF 与大盘集中），
不是短期量能的结果。2026-05/06 两个月（占比 10.8%/8.8%、指数掩盖 0.68/0.74pp）
是这条观察最成立的时候，但那不是缩量造成的。</div>"""

    # ---------- 结论 ----------
    concl = """<div class="note-box" style="border-color:var(--accent)">
<b>把「痕迹消失」换成「痕迹不可归因」。</b><br><br>
你原来的表述是「政策意图越来越公开，执行痕迹越来越不可观测」。
实测下来，前半句对，后半句要改。痕迹没有消失：2015 是 +15.7pp 的银行超额，
2026 是 +6.1pp 的银行超额，同一套指标两边都测得出，强度差 2.3 倍，可解释为篮子稀释。
<br><br>
真正的问题不是<b>可观测性</b>（observability），是<b>可识别性</b>（identifiability）：
你看到了「银行相对抗跌」，但无法区分这是国家队买、是避险资金、还是 beta。
2015 年也一样——证金入市首日银行 +15.7pp，但你同样不知道这 15.7pp 里
有多少是证金、有多少是跟风的游资。差别只在信噪比：15.7pp 高到不用归因也能下结论，
6.1pp 低到必须归因，而归因不了。
<br><br>
<b>这也回答了最后那个问题：接份额数据也解决不了。</b>
份额是全体持有人加总的匿名总量，它能告诉你「份额逆势增加了」，
不能告诉你「谁买的」。要回答「谁」，只有三条路：龙虎榜（仅异动股）、
前十大持有人（半年报、滞后 2–3 个月）、证金/汇金自身财报（年度）。
份额能提高的是<b>观测频率</b>，不是<b>归因能力</b>。
</div>"""

    intent = """<div class="note-box">
<b>关于「意图」：它是三件事里唯一不可证伪的。</b><br><br>
「作用」和「实际情况」都能找到可观测推论去反驳；「意图」不能。
因为同一个可观测结果，可以被任意多个意图解释：
银行抗跌既可以是「托底」，也可以是「避险资金轮动」，还可以是「beta」。
三者对数据的预测完全一样，没有任何观测能区分它们。
<br><br>
所以「意图越来越清晰」这句话，严格说不是实证命题，是<b>叙事</b>。
它的证据来自公告、讲话、人事——那些不是市场数据，也无法被市场数据反驳。
把它和「痕迹」放在同一个句子里对比，会让人误以为两者是同一层的判断，
其实一个是文本，一个是数据。
<br><br>
本报告能做的只有一件事：把「作用」这一层的可证伪推论挑出来，逐条打。
打完之后，「意图」既没有被证实，也没有被证伪——它只是被移出了可检验范围。
</div>"""

    # ---------- 修正叙事 ----------
    revised = card("修正后的表述（可直接替换原文相应段落）", """
<thead><tr><th style="width:26%">原文</th><th>修正</th></tr></thead>
<tbody>
<tr><th>工具越宽越像央行，越窄越像产业基金</th>
<td>保留。这条是逻辑推演，本地数据既不支持也不否定（2024 年不在样本内）。</td></tr>
<tr><th>ETF 申赎不产生二级成交额，所以托底看不见</th>
<td>改成：<b>ETF 申赎不产生二级成交额，但申购会把买盘传导到成分股，且套利对冲会留下成交。
痕迹可观测，只是被篮子宽度稀释约 2.3 倍。</b></td></tr>
<tr><th>跌&gt;1% 日 ETF 成交额只有 1.05×，大跌日不放大</th>
<td>改成：<b>按 ETF 自身量比口径，涨跌日差异不显著（p=0.48）；按占全市场成交额比重口径，
跌日反而放大（1.13× vs 1.02×，p=0.05）；跌&gt;3% 的极端日量比 1.55×。</b></td></tr>
<tr><th>用成交额找 ETF 时代的国家队，方法本身是错的</th>
<td>部分保留，但理由要换：<b>不是「申赎不留痕」，是「成交额里混着 70% 的行业/主题交易盘」</b>
（股票型 ETF 成交额中行业/主题占 55–71%），信噪比被交易盘淹没。</td></tr>
<tr><th>三条约束互斥，最先放弃「不缩量」</th>
<td>改成：<b>「低波动 + 高换手」在 263 个月里有 34 个月并存（高于独立期望），
所以三角不成立；但这 34 个月正收益只有 35%，说明真正从未被放弃的是「不过快上涨」。</b></td></tr>
<tr><th>缩量是政策失效的第一个证据</th>
<td>改成：<b>缩量之后次月表现（−1.95%）好于放量之后（−4.26%），
缩量不是失效信号，放量才更像是情绪高潮。</b></td></tr>
<tr><th>小市值和题材股的下跌不会被指数掩盖</th>
<td>改成：<b>指数确实会掩盖，但掩盖最严重的是放量日（+0.317pp）而不是缩量日（+0.089pp）；
小盘流动性占比在 13 个月里从 17.9% 降到 12.5%，是结构性迁移而非缩量所致。</b></td></tr>
<tr><th>要把它变成实证，只需要 ETF 历史份额</th>
<td>改成：<b>份额能提高观测频率，不能提高归因能力。要归因，需要龙虎榜、前十大持有人或证金财报。</b></td></tr>
</tbody>""")

    html_doc = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>国家队叙事证伪报告</title><style>{css}</style></head><body><div class="wrap">
<h1>国家队叙事 · 证伪报告</h1>
<div class="sub">对「工具换了三次 / 痕迹消失 / 不可能三角 / 慢牛会计判据」的可检验化与反证 ·
数据 tick-stock-panel 本地 · 个股日线 2005-01 ~ 2026-12-11（263 个月）· ETF 日线 2025-11-04 ~ 2026-12-10</div>

<div class="note-box"><b>一句话结论。</b>
你原论证里有三条最关键的实证支撑不成立：数据边界假设错（2015 在样本内）、
唯一的读数不显著（p=0.48）、「痕迹消失」是指标选错（行业横截面能测到，强度衰减 2.3 倍）。
但换一套更严格的判据之后，<b>「托底不可检测」这个结论反而被更强的证据支持</b>——
控制 beta 后，2015 和 2026 都没有不对称买盘痕迹。
真正的问题从「看不见」变成了「看见了但归不了因」。</div>

<h2>一 · 证伪总表</h2>
{summary}

<h2>二 · 唯一的实证读数为什么站不住</h2>
{f2}
{f2_note}

<h2>三 · 「痕迹消失」被证伪：痕迹只是被篮子稀释</h2>
{f3}
{f3_note}

<h2>四 · 但托底本身测不出来（这一步也推翻了我的初判）</h2>
{f5}
{f5_note}

<h2>五 · 不可能三角不存在，但「不过快上涨」从未被放弃</h2>
{f6}
{f6_note}

<h2>六 · 缩量不是失效信号</h2>
{f7}
{f7_note}

<h2>七 · 会计判据：可测、必要，但不充分</h2>
{f8}
{f8_note}

<h2>八 · 小盘流动性：方向反了，但「在抽干」是真的</h2>
{s34}
{s34_note}

<h2>九 · 结论</h2>
{concl}
{intent}

<h2>十 · 修正对照表</h2>
{revised}

<div class="note-box" style="margin-top:24px">
<b>方法与复现。</b>
脚本 <code>analysis/_diag_national_team_p1.py</code> ~ <code>p6.py</code>；
中间结果 <code>data/research/national_team/</code>。
关键口径：ETF 量比 = 当日成交额 / 前 20 日均额（不含当日）；
涨跌停按板规则自算（主板 10% / 创业科创 20% / 北交所 30% / ST 5%）；
市值 = close × total_shares（当前股本，存在幸存者偏差，用于横截面分组）；
置换检验 20000 次。龙虎榜本地目录无 <code>date=*/part.parquet</code> 分区，2015 不可验证。
</div>
</div></body></html>"""
    return html_doc


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print("written", OUT, OUT.stat().st_size, "bytes")
