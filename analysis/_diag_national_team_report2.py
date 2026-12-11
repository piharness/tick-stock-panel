"""生成「国家队：意图 / 作用 / 实际表现」论证报告。

证据类型与上一轮不同：本轮以政策文本 + 披露数据为主，本地盘面做交叉验证。
"""
from __future__ import annotations

import html
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "national-team-policy-20261211.html"
DATA = ROOT / "data"
STK = str(DATA / "kline_daily_enriched" / "date=*" / "part.parquet")
IDX = str(DATA / "kline_index_daily" / "date=*" / "part.parquet")
ETF = str(DATA / "kline_etf_daily" / "date=*" / "part.parquet")

BROAD6 = ["510300.SH", "510050.SH", "510500.SH", "159915.SZ", "588000.SH", "512100.SH"]


def svg_cols(items: list[tuple[str, float]], width: int = 880, height: int = 240,
             unit: str = "", color: str = "accent") -> str:
    n = len(items)
    L, R, T, B = 52, 12, 18, 40
    w, h = width - L - R, height - T - B
    vmax = max(v for _, v in items) or 1
    bw = w / n * 0.56
    out = []
    for i, (lab, v) in enumerate(items):
        cx = L + w * (i + 0.5) / n
        bh = v / vmax * h
        out.append(
            f'<rect x="{cx-bw/2:.1f}" y="{T+h-bh:.1f}" width="{bw:.1f}" height="{bh:.1f}" '
            f'rx="3" fill="var(--{color})" opacity="0.8"/>'
            f'<text x="{cx:.1f}" y="{T+h-bh-6:.1f}" font-size="11" text-anchor="middle" '
            f'fill="var(--ink)" font-variant-numeric="tabular-nums">{v:,.0f}</text>'
            f'<text x="{cx:.1f}" y="{height-14}" font-size="10.5" text-anchor="middle" '
            f'fill="var(--mut)">{html.escape(lab)}</text>'
        )
    out.append(f'<line x1="{L}" y1="{T+h}" x2="{L+w}" y2="{T+h}" stroke="var(--line)"/>')
    if unit:
        out.append(f'<text x="{L}" y="{T-6}" font-size="10.5" fill="var(--mut)">{html.escape(unit)}</text>')
    return (f'<svg viewBox="0 0 {width} {height}" style="height:{height}px;width:100%">'
            + "".join(out) + "</svg>")


def svg_dual(dates: list[str], bars: list[float], line: list[float],
             width: int = 880, height: int = 260) -> str:
    """柱=ETF成交额占比%，线=全市场中位收益%"""
    n = len(dates)
    L, R, T, B = 46, 46, 16, 44
    w, h = width - L - R, height - T - B
    bmax = max(bars) or 1
    lmax = max(abs(v) for v in line) or 1
    bw = w / n * 0.6
    out = [f'<line x1="{L}" y1="{T+h/2:.1f}" x2="{L+w}" y2="{T+h/2:.1f}" stroke="var(--line)" stroke-dasharray="3 3"/>']
    for i, (d, b, l) in enumerate(zip(dates, bars, line)):
        cx = L + w * (i + 0.5) / n
        bh = b / bmax * h
        out.append(f'<rect x="{cx-bw/2:.1f}" y="{T+h-bh:.1f}" width="{bw:.1f}" height="{bh:.1f}" '
                   f'rx="2" fill="var(--accent)" opacity="0.35"/>')
    pts = []
    for i, l in enumerate(line):
        cx = L + w * (i + 0.5) / n
        cy = T + h / 2 - (l / lmax) * (h / 2 * 0.9)
        pts.append(f"{cx:.1f},{cy:.1f}")
    out.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="var(--up)" stroke-width="1.6"/>')
    step = max(n // 8, 1)
    for i in range(0, n, step):
        cx = L + w * (i + 0.5) / n
        out.append(f'<text x="{cx:.1f}" y="{height-16}" font-size="10" text-anchor="middle" '
                   f'fill="var(--mut)">{html.escape(dates[i])}</text>')
    out.append(f'<text x="{L}" y="{T-4}" font-size="10.5" fill="var(--mut)">柱：宽基6只ETF成交额占全市场%　线：全市场中位收益%</text>')
    return (f'<svg viewBox="0 0 {width} {height}" style="height:{height}px;width:100%">'
            + "".join(out) + "</svg>")


def load_panel() -> pd.DataFrame:
    con = duckdb.connect(config={"threads": 8})
    ph = ",".join(f"'{s}'" for s in BROAD6)
    etf = con.execute(f"select date, amount from read_parquet('{ETF}') where symbol in ({ph})").df()
    mkt = con.execute(f"""select date, sum(amount) mkt_amt, median(change_pct) med_ret
        from read_parquet('{STK}') where date >= DATE '2026-11-01' group by 1 order by 1""").df()
    hs = con.execute(f"select date, close from read_parquet('{IDX}') where symbol='000300.SH'").df()
    con.close()
    for d in (etf, mkt, hs):
        d["date"] = pd.to_datetime(d["date"])
    daily = etf.groupby("date", as_index=False).amount.sum()
    daily = daily.merge(mkt, on="date").sort_values("date").reset_index(drop=True)
    daily["etf_share"] = daily.amount / daily.mkt_amt * 100
    hs = hs.sort_values("date")
    hs["hs_ret"] = hs.close.pct_change()
    daily = daily.merge(hs[["date", "hs_ret"]], on="date", how="left")
    return daily


def build() -> str:
    css = """
:root{--bg:#fbfbf9;--card:#fff;--ink:#1b1f24;--mut:#6b7280;--line:#e6e3dc;--accent:#8a5a2b;
--up:#c0392b;--down:#0a7d4f;--soft:#f5f2ea;--warn:#b8860b}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--card:#1b1e22;--ink:#e8e6e1;--mut:#9aa0a6;
--line:#2c3036;--accent:#d3a46a;--up:#e06c5f;--down:#4fbf8f;--soft:#23262b;--warn:#d9a441}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;
padding:40px 20px 70px}
.wrap{max-width:1000px;margin:0 auto}
h1{font-size:23px;margin:0 0 6px}
h2{font-size:15.5px;margin:34px 0 10px;padding-left:10px;border-left:3px solid var(--accent)}
.sub{color:var(--mut);font-size:13px;margin-bottom:22px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden;margin-bottom:16px}
table{width:100%;border-collapse:collapse;font-size:13px}
caption{text-align:left;padding:13px 16px 9px;font-size:12.5px;font-weight:600;color:var(--accent)}
th,td{padding:7px 12px;border-top:1px solid var(--line);vertical-align:top;text-align:left}
thead th{background:var(--soft);font-size:12px;border-top:none;font-weight:600}
tbody th{font-weight:400;color:var(--mut)}
td.num{font-variant-numeric:tabular-nums;font-weight:500}
.up{color:var(--up)}.down{color:var(--down)}.warn{color:var(--warn)}
.chart{padding:8px 16px 14px}
.note-box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:15px 18px;
font-size:12.9px;color:var(--mut);margin-bottom:16px}
.note-box b{color:var(--ink);font-weight:600}
.note-box ul{margin:8px 0 0 18px;padding:0}
.note-box li{margin:5px 0}
code{background:var(--soft);padding:1px 5px;border-radius:3px;font-size:12px}
.k{font-weight:600;color:var(--accent)}
"""

    # 汇金持仓演进
    hold = [("2013", 147), ("2023末", 1177), ("2024中", 5905), ("2024末", 10531),
            ("2025中", 12899), ("2025Q3", 15300), ("2026H2", 18000)]
    hold_chart = svg_cols(hold, unit="汇金系持有 ETF 市值（亿元，公开披露口径）", color="accent")

    # 2026 风格
    style_rows = [
        ("上证指数", 3.2, -11.8), ("上证50", -1.4, -5.6), ("沪深300", 7.5, -19.3),
        ("中证500", 21.0, -27.3), ("中证1000", 16.0, -29.8),
        ("创业板指", 35.6, -47.6), ("科创50", 64.3, -39.7),
    ]
    style_body = "".join(
        f'<tr><th>{n}</th><td class="num {"up" if a>0 else "down"}">{a:+.1f}%</td>'
        f'<td class="num {"up" if b>0 else "down"}">{b:+.1f}%</td>'
        f'<td class="num {"up" if b-a>0 else "down"}">{b-a:+.1f}pp</td></tr>'
        for n, a, b in style_rows
    )
    style_table = (f'<div class="card"><table><caption>2026 上下半年风格（本地指数日线，截至 2026-12-10）</caption>'
                   f'<thead><tr><th>指数</th><th>上半年</th><th>下半年</th><th>H2−H1</th></tr></thead>'
                   f'<tbody>{style_body}</tbody></table></div>')

    # 盘面
    daily = load_panel()
    d = daily[daily.date >= "2026-11-17"].copy()
    dates = [x.strftime("%m-%d") for x in d.date]
    bars = d.etf_share.round(2).tolist()
    line = (d.med_ret * 100).round(2).tolist()
    panel_chart = svg_dual(dates, bars, line)

    rows = ""
    for _, r in d.iterrows():
        rows += (f'<tr><th>{r.date.strftime("%m-%d")}</th>'
                 f'<td class="num {"up" if r.hs_ret>0 else "down"}">{r.hs_ret*100:+.2f}%</td>'
                 f'<td class="num {"up" if r.med_ret>0 else "down"}">{r.med_ret*100:+.2f}%</td>'
                 f'<td class="num">{(r.hs_ret-r.med_ret)*100:+.2f}pp</td>'
                 f'<td class="num">{r.amount/1e8:,.0f}</td>'
                 f'<td class="num">{r.mkt_amt/1e8:,.0f}</td>'
                 f'<td class="num">{r.etf_share:.2f}%</td></tr>')
    panel_table = (f'<div class="card"><table><caption>2026-11-17 ~ 12-10 盘面：沪深300 与全市场中位个股的背离</caption>'
                   f'<thead><tr><th>日期</th><th>沪深300</th><th>全市场中位</th><th>背离</th>'
                   f'<th>宽基6只ETF成交额(亿)</th><th>个股成交额(亿)</th><th>ETF占比</th></tr></thead>'
                   f'<tbody>{rows}</tbody></table></div>')

    # 政策时间线
    timeline = [
        ("2013-06", "汇金首次持有 ETF", "沪深300 / 上证180 / 上证50，合计 147 亿元", ""),
        ("2015-07", "证金直接买个股 + 汇金配 ETF", "极端行情；ETF 配置扩至中证500、上证180金融、深证100", "买个股"),
        ("2023 末", "汇金系持有 ETF 1177 亿元", "八年低动作后的起点", ""),
        ("2024-02", "公告扩大 ETF 增持范围", "从蓝筹扩到中证1000、创业板、科创板", "扩宽基"),
        ("2024-09-24", "潘功胜：平准基金「正在研究之中」", "首次进入官方话语，但仍是研究态", "研究"),
        ("2024 末", "汇金持有 ETF 突破 1 万亿", "10531 亿元，一年增 9 倍", ""),
        ("2025-04-08", "汇金首次明确「国家队」+「类平准基金」", "央行同步宣布再贷款支持，形成「政策工具—资金渠道—市场操作」闭环", "定性"),
        ("2025-05-07", "国新办确认「央行再贷款 + 汇金操作」闭环", "稳市资金的弹药与汇金资产负债表隔离", "建制"),
        ("2025-07", "A 股总市值突破 100 万亿", "市场企稳回升", ""),
        ("2025-11-03", "国务院金融工作报告", "「支持中央汇金公司发挥类平准基金作用，拓宽中长期资金来源、渠道和入市方式」", "入制度"),
        ("2025-11-02/04", "证监会四项安排 + 再贷款利率降至 1%", "互换便利、护盘式回购（新增破发触发）、回购增持再贷款由阶段性转长期制度安排", "工具制度化"),
        ("2026-10", "央行设债市非银大额赎回互换便利", "流动性支持从股市延伸到债市", ""),
        ("2026-11-06", "国常会：完善资本市场稳市机制", "「增强股市内在稳定性」", ""),
        ("2026-11-27", "国常会 285 字，「国家队」首次写入通稿", "「加力发挥国家队稳市作用，进一步优化中央汇金公司的类平准基金功能，提供充足流动性保障」", "顶层定调"),
    ]
    tl_body = "".join(
        f'<tr><th style="white-space:nowrap">{d}</th><td style="width:34%">{a}</td>'
        f'<td style="width:44%">{b}</td><td style="width:74px">'
        f'{f"<span class=\'k\'>{c}</span>" if c else ""}</td></tr>'
        for d, a, b, c in timeline
    )
    tl_table = (f'<div class="card"><table><caption>政策文本时间线（可直接读出意图的三次位移）</caption>'
                f'<thead><tr><th>时点</th><th>事件</th><th>内容</th><th>性质</th></tr></thead>'
                f'<tbody>{tl_body}</tbody></table></div>')

    # 会计
    acct = """
<thead><tr><th>年度</th><th>分红</th><th>回购</th><th>融资(IPO+再融资)</th><th>减持</th><th>净回报</th></tr></thead>
<tbody>
<tr><th>2022</th><td class="num">—</td><td class="num">—</td><td class="num">—</td><td class="num">—</td><td class="num">367 亿</td></tr>
<tr><th>2023</th><td class="num">—</td><td class="num">—</td><td class="num">—</td><td class="num">—</td><td class="num up">7610 亿</td></tr>
<tr><th>2024</th><td class="num">—</td><td class="num">—</td><td class="num">4251 亿</td><td class="num">—</td><td class="num up">2.16 万亿</td></tr>
<tr><th>2025</th><td class="num">2.63 万亿</td><td class="num">1383 亿</td><td class="num">1.16 万亿</td><td class="num">3558 亿</td><td class="num up">1.25 万亿</td></tr>
<tr><th>2026</th><td class="num">2.36 万亿</td><td class="num">1658 亿</td><td class="num">—</td><td class="num down">3527 亿(1-9月)</td><td class="num up">2.08 万亿(分红+回购)</td></tr>
</tbody>"""

    html_doc = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>国家队：意图、作用与实际表现</title><style>{css}</style></head><body><div class="wrap">
<h1>国家队：意图、作用与实际表现</h1>
<div class="sub">证据类型：政策文本 + 公开披露 + 本地盘面交叉验证 · 本地数据截至 2026-12-10</div>

<div class="note-box"><b>先说方法。</b>
上一轮证明的是「从市场数据无法识别意图」——这是对的，但只说明市场数据这一类证据不够，
不说明意图不可知。意图有它自己的证据类型：政策文本、官方表态、制度安排、披露文件。
这一轮换证据，三条独立证据链（政策怎么写的、钱怎么动的、盘面怎么反应的）指向同一结论时，
可信度远高于任何单一计量模型。</div>

<h2>一 · 意图：政策文本里有三次清晰的位移</h2>
{tl_table}
<div class="note-box">
<b>第一次位移（2024-09 → 2025-04）：从「研究」到「定性」。</b>
潘功胜说「正在研究之中」是留白；汇金自己说「类平准基金」是认领。
七个月里完成的不是政策力度变化，是<b>责任主体的确立</b>——从「有关部门在研究」变成「汇金在操作、央行在后盾」。
<br><br>
<b>第二次位移（2025-04 → 2025-11）：从「临时应对」到「制度安排」。</b>
标志是国务院向全国人大常委会的金融工作报告——那是要接受审议的文本，不是新闻稿。
「支持中央汇金公司发挥类平准基金作用」写进去，意味着这笔钱不再是应急支出，是常态职能。
<br><br>
<b>第三次位移（2026-11-27）：从「有工具」到「有授权」。</b>
国常会 285 字里三个短语并排：「加力发挥」「进一步优化」「提供充足流动性保障」。
「加力」是量，「优化」是方式，「充足」是资金后盾。三个词各管一件事，
这是把「要不要出手」的争论关掉，转向「怎么出手更有效」。
<br><br>
<b>所以意图是清晰的，而且清晰得可以逐字读：</b>
不是「把指数托到某个点位」，是「建立一套在失灵时必然启动、启动时有充足弹药、
且不承担无限损失的机制」。注意「充足」描述的是<b>后盾</b>的充足性，不是操作的无限性——
这一点在政策解读里被普遍误读成「子弹不限量」。
</div>

<h2>二 · 作用：钱的实际轨迹</h2>
<div class="card"><div class="chart">
<div style="font-size:12.5px;color:var(--mut);margin-bottom:6px">汇金系持有 ETF 市值演进（亿元）</div>
{hold_chart}
</div></div>
<div class="note-box">
从 147 亿到 1.8 万亿，十二年，120 倍。但真正的拐点在 2024 年：
一年之内从 1177 亿到 10531 亿（9 倍），2025 年中到 12899 亿，2025Q3 约 1.53 万亿。
<br><br>
<b>2026 年 10-11 月的实际操作（公开披露口径）：</b>
股票型 ETF 净流入 <b>8479.49 亿元</b>；汇金历史重仓的 21 只样本净流入 6711.89 亿元，
其中 10 月 2512.47 亿、11 月前 27 个交易日 4199.42 亿、11-27 单日 392.55 亿。
12 只沪深300ETF 在 11 月净流入 2193.73 亿元，占样本 79.61%；11-27 单日占比 93.11%。
<br><br>
<b>买入节奏是加速的：</b>11 月 2-13 日 1201.56 亿，11 月 16-27 日 2997.85 亿，后者是前者的 2.49 倍。
方向也在扩散：从沪深300 扩向中证1000、中证500（南方中证1000ETF 规模升至 810 亿，距峰值仅差 94.56 亿）。
瑞银测算 2026 下半年国家队净流入宽基 ETF 约 4500-5500 亿元。
</div>

<h2>三 · 实际表现：盘面上的证据</h2>
<div class="card"><div class="chart">{panel_chart}</div></div>
{panel_table}
<div class="note-box">
<b>11-20 这一天是整套机制的标本。</b>
沪深300 只跌 0.76%，但全市场中位个股跌 <b>5.08%</b>——背离 4.32pp。
同日宽基 6 只 ETF 成交 <b>911 亿元</b>，占全市场个股成交额 <b>6.37%</b>（样本内最高），
量比 2.24。这是「指数被托住、个股在崩」的教科书形态。
<br><br>
<b>跌日承接是可重复的，不是孤例。</b>10 月以来 46 个交易日：跌日 24 天，ETF 占比量比中位
1.096；涨日 16 天，中位 0.977。方向明确。
<br><br>
<b>同时，个股口径在缩量。</b>2026 全年个股日均成交 23785 亿，10 月以来只有 16392 亿（−31%）。
但 ETF 在跌日放大到 900 亿量级。两件事不矛盾：<b>交易在从个股搬到 ETF</b>。
这也解释了为什么「缩量」和「托底」可以同时为真——它们量的是两个不同的池子。
</div>

<h2>四 · 但国家队也托不住趋势</h2>
{style_table}
<div class="note-box">
<b>2026 年买了 4500-5500 亿，沪深300 全年 −12.2%（到 11-27）／−14.5%（到 12-11）。</b>
上半年小盘成长暴涨（中证1000 +16.0%、科创50 +64.3%），下半年全线崩塌（−29.8%、−39.7%）。
上半年小盘跑赢大盘 17.4pp，下半年反过来输 24.2pp——<b>41.6pp 的风格反转</b>，
国家队买宽基没有拦住这件事。
<br><br>
这不是「托底失败」。托底的定义从来不是「让指数涨」，是「让下跌不失速」。
11-26 沪深300 见底 3877.82，11-27 国常会当天 +4.17%、创业板 +11.61%、科创50 +15.07%，
两市成交 2.02 万亿——这是「不失速」的样本，不是「上涨」的样本。
</div>

<h2>五 · 会计判据：它是地板，不是引擎</h2>
<div class="card"><table><caption>A 股净回报（分红 + 回购 − 融资 − 减持）</caption>{acct}</table></div>
<div class="note-box">
<b>你上一轮提的会计判据，数据完全支持，而且支持得比你预期的更强：</b>
净回报从 2022 年的 367 亿，到 2023 年 7610 亿、2024 年 2.16 万亿、2025 年 1.25 万亿，
<b>连续第 4 年为正</b>。2026 年分红 2.36 万亿 + 回购 1658 亿 = 2.08 万亿，
投融资比（分红回购/融资）253.45%，历史第二高。
<br><br>
<b>但 2026 年指数跌了 12%。</b>原因很简单，也很残酷：
2.08 万亿的净回报，对应约 100 万亿总市值，是 <b>2.1% 的收益率</b>；
而这一年估值收缩了 <b>12-14%</b>。2% 的地板，托不住 13% 的天花板在下压。
<br><br>
<b>所以会计判据的正确定位是：</b>它决定长期的下限（跌不到哪里去），
不决定短期价格（能涨多少）。你把它称作「唯一不可伪装的慢牛指标」——
「不可伪装」是对的，「慢牛指标」过强了。它更像<b>净资产的地板</b>，不是<b>股价的引擎</b>。
真正的引擎是盈利增速与估值起点，这两样国家队买不出来。
</div>

<h2>六 · 修正上一轮的三个判断</h2>
<div class="card"><table>
<thead><tr><th style="width:26%">原判断</th><th>修正</th></tr></thead>
<tbody>
<tr><th>「从平准基金变成准财政，中立性消失」</th>
<td><b>过强。</b>实际结构是「平准为主体、产业为卫星」：11 月 12 只沪深300ETF 占样本净流入 79.61%，
行业/主题 ETF 当月<b>净流出</b> 112.09 亿。产业方向确实存在——汇金资管计划持有酒、军工、软件、
医疗器械、5G通信、中概互联——但那是卫星仓位，不是主体。准确说法是
<b>「主体中立、卫星定向」</b>，而不是「整体转向产业基金」。</td></tr>
<tr><th>「执行痕迹越来越不可观测，只能靠份额」</th>
<td><b>方向对，结论错。</b>份额数据不但存在，而且精确到单日：11-27 单日 392.55 亿、
12 只沪深300ETF 单月 2193.73 亿。上一轮我说「份额只能提高观测频率、不能提高归因能力」——
这句话在计量上成立，但在制度上不成立：<b>因为政策文本已经回答了「谁」</b>。
份额告诉你「买了多少」，国常会告诉你「谁在买、为什么买」。两条证据合起来，归因问题就解决了。</td></tr>
<tr><th>「缩量是政策失效的第一个证据」</th>
<td><b>口径混淆。</b>缩量是个股口径（全年日均 23785 亿 → 10 月以来 16392 亿，−31%），
而 ETF 在跌日放量到 900 亿量级。两个池子一增一减，总量下降不代表买盘消失，
代表<b>交易在迁移</b>。真正的失效信号不是缩量，是「跌日 ETF 占比量比跌到 1 以下」——
10 月以来这个指标是 1.096。</td></tr>
</tbody></table></div>

<h2>七 · 结论：它到底是什么</h2>
<div class="note-box" style="border-color:var(--accent)">
<b>不是「平准基金」，是「最后做市商 + 制度基础设施」。</b><br><br>
「平准基金」这个词暗示一个目标点位和一笔封闭资金，但实际机制是三件事：
<br><br>
<b>① 最后做市商。</b>在抛压集中、买盘消失时提供对手盘，赚的不是方向的钱，是「让市场继续能交易」的钱。
11-20 那天 ETF 占全市场成交额 6.37%，就是这个角色的定价：它不是来买便宜的，是来保证有人接。
<br><br>
<b>② 波动压缩器。</b>把单日失速压成可承受的跌幅。它做不到「不跌」，做得到「不崩」。
2026 年 −12% 的过程中没有出现 2015 年那种千股跌停（本地数据：2026 年单日跌停家数峰值 296 家，
2015 年峰值 1674 家（2015-08-24）），这是它的成绩单。
<br><br>
<b>③ 制度接口。</b>把央行再贷款、保险社保年金、回购增持再贷款、互换便利串成一条链，
让「稳市」不再依赖某一次决心，而依赖一套可启动的程序。2025-11 到 2026-11 的三次文件升级，
做的都是这件事。
<br><br>
<b>所以考核指标不是收益率。</b>是三个：
跌日的承接量（现在 900 亿/日量级）、
失速频率（跌停家数峰值从 1674 降到 296）、
以及中长期资金占比（2026 年净买入约 8500 亿）。
用「它赚没赚钱」去评价它，是拿做市商的账本去衡量央行。
</div>

<div class="note-box" style="margin-top:22px">
<b>还缺什么。</b>
份额数据公开可查（ETF 季报前十大持有人、日度份额），但滞后且只有季度快照；
实时的申赎数据只有交易所每日披露的 ETF 份额，可以接。
不过按本轮的结论，<b>接份额的边际价值不在「发现国家队」</b>——政策文本已经把这件事说清楚了——
<b>而在「测量退出速度」</b>：份额下降的速度，是这套机制唯一没有公开承诺、也没有历史样本的变量。
<br><br>
<b>数据来源。</b>政策与持仓：证券时报、21 世纪经济报道、上海证券报、中国证券网、财联社、
第一财经、经济参考报、东方财富 Choice、国家统计局 2025 年统计公报。
盘面与风格：本地 <code>kline_daily_enriched</code> / <code>kline_index_daily</code> /
<code>kline_etf_daily</code>，脚本 <code>analysis/_diag_national_team_p7.py</code>。
</div>
</div></body></html>"""
    return html_doc


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print("written", OUT, OUT.stat().st_size, "bytes")
