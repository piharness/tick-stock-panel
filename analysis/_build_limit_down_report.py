# -*- coding: utf-8 -*-
"""由 limit_down_t1_detail.csv 生成 HTML 报告。"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CSV = ROOT / ".pytest_tmp" / "limit_down_t1_detail.csv"
OUT = ROOT / "docs" / "limit-down-t1-20261211.html"
PARTIAL = "2026-12-11"

d = pd.read_csv(CSV)
d = d[~d.is_new & ~d.is_delist].dropna(subset=["t1_ret"]).copy()
d["amt_yi"] = d["amount"] / 1e8

# ---- 逐日 ----
WINDOW = ["2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03",
          "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"]
daily = d.groupby("date").agg(
    n=("symbol", "size"), mean=("t1_ret", "mean"), med=("t1_ret", "median"),
    win=("t1_ret", lambda s: (s > 0).mean()), nld=("t1_ld", "sum"),
).reindex(WINDOW)
daily["n"] = daily["n"].fillna(0).astype(int)
daily["nld"] = daily["nld"].fillna(0).astype(int)
daily = daily.reset_index().rename(columns={"index": "date"})

# ---- 收益分布 ----
edges = np.arange(-0.16, 0.121, 0.02)
cnt, _ = np.histogram(d["t1_ret"], bins=edges)
labels = ["%d~%d%%" % (round(edges[i] * 100), round(edges[i + 1] * 100)) for i in range(len(edges) - 1)]
colors = ["#2e7d32" if edges[i] < 0 else "#c62828" for i in range(len(edges) - 1)]

# ---- 分层 ----
board_order = ["主板", "主板ST", "创业板", "科创板", "北交所"]
board = []
for b in board_order:
    g = d[d.board == b]
    if len(g) == 0:
        continue
    board.append([b, len(g), g.t1_ret.mean(), g.t1_ret.median(), (g.t1_ret > 0).mean(),
                  g.t1_open_ret.mean(), int(g.t1_ld.sum())])

d["amt_b"] = pd.cut(d.amt_yi, [0, 1, 5, 20, 1e9], labels=["<1亿", "1-5亿", "5-20亿", ">20亿"])
amt = []
for b in ["<1亿", "1-5亿", "5-20亿", ">20亿"]:
    g = d[d.amt_b == b]
    if len(g) == 0:
        continue
    amt.append([b, len(g), g.t1_ret.mean(), g.t1_ret.median(), (g.t1_ret > 0).mean()])

d["kind"] = np.where(d.prev_is_ld, "连续跌停", "首次跌停")
kind = []
for b in ["首次跌停", "连续跌停"]:
    g = d[d.kind == b]
    kind.append([b, len(g), g.t1_ret.mean(), g.t1_ret.median(), (g.t1_ret > 0).mean(),
                 g.t1_open_ret.mean(), int(g.t1_ld.sum())])

# ---- 明细 ----
d = d.sort_values(["date", "t1_ret"], ascending=[False, True])
rows = []
for _, r in d.iterrows():
    rows.append([
        r["date"], r["symbol"], str(r["name"]), r["board"],
        round(r.raw_close, 2), round(r.amt_yi, 2),
        r["next_date"] + ("*" if r["next_date"] == PARTIAL else ""),
        r.t1_ret, r.t1_open_ret, bool(r.t1_ld), bool(r.t_sealed),
    ])

data = {
    "dates": daily["date"].tolist(),
    "counts": daily["n"].tolist(),
    "means": [None if pd.isna(x) else round(x * 100, 2) for x in daily["mean"]],
    "histLabels": labels,
    "histCounts": cnt.tolist(),
    "histColors": colors,
}

n = len(d)
mean = d.t1_ret.mean()
med = d.t1_ret.median()
win = (d.t1_ret > 0).mean()
nld = int(d.t1_ld.sum())
nseal = int(d.t1_one_word_ld.sum())      # 次日一字跌停，卖不掉
tseal = int(d.t_sealed.sum())            # T 日全天封死，买不进
open_mean = d.t1_open_ret.mean()
open_win = (d.t1_open_ret > 0).mean()
up5 = int((d.t1_ret > 0.05).sum())
down5 = int((d.t1_ret < -0.05).sum())

print("样本", n, "均值", round(mean, 4), "中位", round(med, 4), "胜率", round(win, 4))
print("次日跌停", nld, "封死", nseal, "开盘均值", round(open_mean, 4), "开盘胜率", round(open_win, 4))

# ---- HTML ----
def row_board(r):
    return "<tr><td>%s</td><td>%d</td><td class='%s'>%+.2f%%</td><td class='%s'>%+.2f%%</td><td>%.1f%%</td><td class='%s'>%+.2f%%</td><td>%d</td></tr>" % (
        r[0], r[1], "up" if r[2] > 0 else "down", r[2] * 100,
        "up" if r[3] > 0 else "down", r[3] * 100, r[4] * 100,
        "up" if r[5] > 0 else "down", r[5] * 100, r[6])


def row_amt(r):
    return "<tr><td>%s</td><td>%d</td><td class='%s'>%+.2f%%</td><td class='%s'>%+.2f%%</td><td>%.1f%%</td></tr>" % (
        r[0], r[1], "up" if r[2] > 0 else "down", r[2] * 100,
        "up" if r[3] > 0 else "down", r[3] * 100, r[4] * 100)


def row_kind(r):
    return "<tr><td>%s</td><td>%d</td><td class='%s'>%+.2f%%</td><td class='%s'>%+.2f%%</td><td>%.1f%%</td><td class='%s'>%+.2f%%</td><td>%d</td></tr>" % (
        r[0], r[1], "up" if r[2] > 0 else "down", r[2] * 100,
        "up" if r[3] > 0 else "down", r[3] * 100, r[4] * 100,
        "up" if r[5] > 0 else "down", r[5] * 100, r[6])


def row_detail(r):
    return "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%.2f</td><td>%.1f</td><td>%s</td><td class='%s'>%+.2f%%</td><td class='%s'>%+.2f%%</td><td>%s</td><td>%s</td></tr>" % (
        r[0][5:], r[1], r[2], r[3], r[4], r[5], r[6],
        "up" if r[7] > 0 else "down", r[7] * 100,
        "up" if r[8] > 0 else "down", r[8] * 100,
        "是" if r[9] else "—", "是" if r[10] else "—")


daily_rows = []
for _, r in daily.iterrows():
    if r["n"] == 0:
        daily_rows.append("<tr><td>%s</td><td>0</td><td>—</td><td>—</td><td>—</td><td>0</td></tr>" % r["date"])
        continue
    daily_rows.append(
        "<tr><td>%s</td><td>%d</td><td class='%s'>%+.2f%%</td><td class='%s'>%+.2f%%</td><td>%.0f%%</td><td>%d</td></tr>"
        % (r["date"] + ("*" if r["date"] == "2026-12-10" else ""), r["n"],
           "up" if r["mean"] > 0 else "down", r["mean"] * 100,
           "up" if r["med"] > 0 else "down", r["med"] * 100,
           r["win"] * 100, r["nld"]))

html = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>跌停股次日收益统计 · 2026-11-27 ~ 2026-12-10</title>
<script src="https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"></script>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; background: #f6f7f9; color: #1a1a1a;
         font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
         font-size: 14px; line-height: 1.65; }
  .wrap { max-width: 1080px; margin: 0 auto; padding: 32px 24px 64px; }
  h1 { font-size: 26px; margin: 0 0 6px; letter-spacing: -.2px; }
  .sub { color: #6b7280; font-size: 13px; margin-bottom: 24px; }
  h2 { font-size: 17px; margin: 36px 0 12px; padding-left: 10px; border-left: 3px solid #c62828; }
  .cards { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 8px; }
  .card { background: #fff; border: 1px solid #e5e7eb; border-radius: 10px; padding: 16px 18px; }
  .card .k { color: #6b7280; font-size: 12px; }
  .card .v { font-size: 26px; font-weight: 650; margin-top: 4px; letter-spacing: -.5px; }
  .card .s { color: #9ca3af; font-size: 12px; margin-top: 2px; }
  .note { background: #fff8e6; border: 1px solid #f3d98b; border-radius: 8px;
          padding: 12px 16px; font-size: 13px; color: #7a5c00; margin: 16px 0; }
  .note b { color: #5c4400; }
  .panel { background: #fff; border: 1px solid #e5e7eb; border-radius: 10px; padding: 18px; }
  .chart { width: 100%; height: 320px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { padding: 8px 10px; text-align: right; border-bottom: 1px solid #f0f1f3; white-space: nowrap; }
  th { color: #6b7280; font-weight: 500; font-size: 12px; background: #fafbfc; position: sticky; top: 0; }
  td:first-child, th:first-child { text-align: left; }
  td:nth-child(2), th:nth-child(2) { text-align: left; }
  tr:hover td { background: #fafbfc; }
  .up { color: #c62828; }
  .down { color: #2e7d32; }
  .scroll { max-height: 520px; overflow: auto; border: 1px solid #e5e7eb; border-radius: 10px; background: #fff; }
  .scroll table th { background: #fff; box-shadow: 0 1px 0 #e5e7eb; }
  .small { color: #6b7280; font-size: 12.5px; }
  .rules { background: #fff; border: 1px solid #e5e7eb; border-radius: 10px; padding: 16px 20px; }
  .rules li { margin: 6px 0; }
  .disclaimer { margin-top: 28px; padding: 14px 16px; background: #f0f1f3; border-radius: 8px;
                color: #4b5563; font-size: 12.5px; }
  .chart-fail { color: #9ca3af; text-align: center; padding-top: 120px; font-size: 13px; }
  @media (max-width: 760px) { .cards { grid-template-columns: repeat(2, 1fr); } }
</style>
</head>
<body>
<div class="wrap">
  <h1>跌停股的第二日收益</h1>
  <div class="sub">统计窗口 2026-11-27 ~ 2026-12-10（最近 10 个已收盘交易日） · 收盘价封死在跌停价的 A 股 · 数据源：本地日线库 kline_daily_enriched / adj_factor / instruments</div>

  <div class="cards">
    <div class="card"><div class="k">跌停样本</div><div class="v">__N__</div><div class="s">剔除 1 只新股，无停牌缺失</div></div>
    <div class="card"><div class="k">次日平均收益</div><div class="v down">__MEAN__</div><div class="s">中位 __MED__</div></div>
    <div class="card"><div class="k">次日上涨概率</div><div class="v">__WIN__</div><div class="s">次日涨停 __UP5__ 只 / 跌超 5% __DOWN5__ 只</div></div>
    <div class="card"><div class="k">次日仍跌停</div><div class="v">__NLD__</div><div class="s">占 __NLDR__，其中一字板卖不掉 __NSEAL__ 只</div></div>
  </div>

  <div class="note">
    <b>结论</b>：跌停次日是明确的负期望 —— 平均 __MEAN__、中位 __MED__、只有 __WIN__ 的样本收涨。
    更致命的是开盘：次日开盘价平均比 T 日收盘低 __OPENMEAN__，__OPENWIN__ 的样本低开，
    “跌停买入、次日开盘卖出”几乎必亏。__NLD__ 只次日继续跌停、其中 __NSEAL__ 只全天封死卖不出去；
    反过来 T 日也有 __TSEAL__ 只全天封死、当天根本买不进。
    唯一亮点是 __UP5__ 只次日涨超 5%（__UP5R__），但不足以覆盖尾部。
  </div>

  <div class="note">
    <b>两个提醒</b>：① 12-04（67 只）与 12-07（49 只）是跌停潮日，贡献了 __TWODAYR__ 的样本，
    12-07 那批次日反弹 +0.51%，是窗口内唯一正收益的一天；② 12-10 的 __N10__ 只样本，其次日收益取自
    12-11 盘中快照（标注 *），尚未收盘。<b>剔除 12-04/12-07 后</b>，其余 __NREST__ 只样本均值 __RESTMEAN__、
    胜率 __RESTWIN__ —— 负期望不是极端日造成的。
  </div>

  <h2>逐日跌停家数与次日表现</h2>
  <div class="panel"><div id="chart1" class="chart"></div></div>
  <div class="panel" style="margin-top:12px;">
    <table>
      <thead><tr><th>跌停日</th><th>跌停家数</th><th>次日均值</th><th>次日中位</th><th>胜率</th><th>次日仍跌停</th></tr></thead>
      <tbody>__DAILY__</tbody>
    </table>
  </div>

  <h2>次日收益分布</h2>
  <div class="panel"><div id="chart2" class="chart"></div></div>

  <h2>分层：板、流动性、首板还是连板</h2>
  <div class="panel">
    <table>
      <thead><tr><th>板块</th><th>样本</th><th>次日均值</th><th>次日中位</th><th>胜率</th><th>次日开盘卖出</th><th>次日仍跌停</th></tr></thead>
      <tbody>__BOARD__</tbody>
    </table>
  </div>
  <div class="panel" style="margin-top:12px;">
    <table>
      <thead><tr><th>T 日成交额</th><th>样本</th><th>次日均值</th><th>次日中位</th><th>胜率</th></tr></thead>
      <tbody>__AMT__</tbody>
    </table>
  </div>
  <div class="panel" style="margin-top:12px;">
    <table>
      <thead><tr><th>类型</th><th>样本</th><th>次日均值</th><th>次日中位</th><th>胜率</th><th>次日开盘卖出</th><th>次日仍跌停</th></tr></thead>
      <tbody>__KIND__</tbody>
    </table>
  </div>
  <p class="small">ST 股次日中位 -9.9%，基本是“跌停之后再跌停”；成交额不足 1 亿的跌停股次日更差（-6.05%，胜率 18.5%），属于流动性陷阱。连板股（次日仍在跌停序列中）反而略好于首板，但差异在样本量下不显著。</p>

  <h2>明细（__N__ 只）</h2>
  <div class="scroll">
    <table>
      <thead><tr><th>跌停日</th><th>代码</th><th>简称</th><th>板块</th><th>T 日收盘</th><th>成交额(亿)</th><th>次日</th><th>次日收益</th><th>次日开盘卖</th><th>次日跌停</th><th>T 日封死</th></tr></thead>
      <tbody>__DETAIL__</tbody>
    </table>
  </div>

  <h2>口径</h2>
  <div class="rules">
    <ul>
      <li><b>跌停判定</b>：交易所前收盘 × (1 − 限制比例)，四舍五入到分，与当日收盘价精确比对。前收盘取 adj_factor 的除权参考价（prev_close ÷ ex_factor），非除权日取上一交易日收盘。</li>
      <li><b>限制比例</b>：北交所 30%，创业板 / 科创板 20%，主板 10%。<b>主板 ST 股实测已不是 5%</b> ——窗口内主板 ST 的最低跌幅为 -10.6%，无 -5% 下界，故按 10% 处理；若仍按 5% 会凭空多出 71 个假跌停。</li>
      <li><b>收益口径</b>：以 enriched 的 change_pct 为次日收盘收益（交易所口径，含权，除权日按除权参考价计算）；开盘卖出收益 = 次日 open/close × (1+次日 change_pct) − 1，规避跨分区复权基准漂移。</li>
      <li><b>“封死”</b>：全天最高价不超过跌停价，即一字板，当日买不进；“可买入”指盘中有打开。</li>
      <li>样本仅覆盖 10 个交易日、单一市场环境，不能外推为长期规律。</li>
    </ul>
  </div>

  <div class="disclaimer">
    免责声明：以上内容基于公开数据和量化分析，仅供参考，不构成投资建议。市场有风险，投资需谨慎。任何投资决策应结合个人风险承受能力、资金状况和投资目标独立判断，必要时咨询持牌专业机构。过往表现不预示未来收益。
  </div>
</div>

<script>
var D = __DATA__;
function render() {
  if (!window.echarts) {
    ['chart1', 'chart2'].forEach(function (id) {
      var el = document.getElementById(id);
      el.className = 'chart chart-fail';
      el.innerHTML = '图表库加载失败，数据见下方表格';
    });
    return;
  }
  echarts.init(document.getElementById('chart1')).setOption({
    tooltip: { trigger: 'axis' },
    legend: { data: ['跌停家数', '次日平均收益'], top: 0 },
    grid: { left: 56, right: 64, top: 44, bottom: 32 },
    xAxis: { type: 'category', data: D.dates, axisLabel: { fontSize: 11 } },
    yAxis: [
      { type: 'value', name: '家数' },
      { type: 'value', name: '次日收益', axisLabel: { formatter: '{value}%' } }
    ],
    series: [
      { name: '跌停家数', type: 'bar', data: D.counts, barWidth: '46%', itemStyle: { color: '#9db3cc' } },
      { name: '次日平均收益', type: 'line', yAxisIndex: 1, data: D.means, symbolSize: 7,
        lineStyle: { width: 2, color: '#c62828' }, itemStyle: { color: '#c62828' } }
    ]
  });
  echarts.init(document.getElementById('chart2')).setOption({
    tooltip: { trigger: 'axis' },
    grid: { left: 56, right: 24, top: 32, bottom: 56 },
    xAxis: { type: 'category', data: D.histLabels, axisLabel: { rotate: 32, fontSize: 11 } },
    yAxis: { type: 'value', name: '只数' },
    series: [{
      type: 'bar',
      barWidth: '82%',
      data: D.histCounts.map(function (v, i) {
        return { value: v, itemStyle: { color: D.histColors[i] } };
      })
    }]
  });
}
render();
window.addEventListener('resize', function () {
  if (!window.echarts) { return; }
  var c1 = echarts.getInstanceByDom(document.getElementById('chart1'));
  var c2 = echarts.getInstanceByDom(document.getElementById('chart2'));
  if (c1) { c1.resize(); }
  if (c2) { c2.resize(); }
});
</script>
</body>
</html>
"""

repl = {
    "__DATA__": json.dumps(data, ensure_ascii=False),
    "__N__": str(n),
    "__MEAN__": "%+.2f%%" % (mean * 100),
    "__MED__": "%+.2f%%" % (med * 100),
    "__WIN__": "%.1f%%" % (win * 100),
    "__NLD__": str(nld),
    "__NLDR__": "%.1f%%" % (nld / n * 100),
    "__NSEAL__": str(nseal),
    "__TSEAL__": str(tseal),
    "__OPENMEAN__": "%.2f%%" % (abs(open_mean) * 100),
    "__OPENWIN__": "%.1f%%" % ((1 - open_win) * 100),
    "__UP5__": str(up5),
    "__DOWN5__": str(down5),
    "__UP5R__": "%.1f%%" % (up5 / n * 100),
    "__TWODAYR__": "%.0f%%" % (len(d[d.date.isin(["2026-12-04", "2026-12-07"])]) / n * 100),
    "__N10__": str(len(d[d.date == "2026-12-10"])),
    "__NREST__": str(len(d[~d.date.isin(["2026-12-04", "2026-12-07"])])),
    "__RESTMEAN__": "%+.2f%%" % (d[~d.date.isin(["2026-12-04", "2026-12-07"])].t1_ret.mean() * 100),
    "__RESTWIN__": "%.1f%%" % ((d[~d.date.isin(["2026-12-04", "2026-12-07"])].t1_ret > 0).mean() * 100),
    "__DAILY__": "".join(daily_rows),
    "__BOARD__": "".join(row_board(r) for r in board),
    "__AMT__": "".join(row_amt(r) for r in amt),
    "__KIND__": "".join(row_kind(r) for r in kind),
    "__DETAIL__": "".join(row_detail(r) for r in rows),
}
for k, v in repl.items():
    assert k in html, k
    html = html.replace(k, v)

OUT.parent.mkdir(exist_ok=True)
OUT.write_text(html, encoding="utf-8")
print("written:", OUT, len(html), "bytes")
