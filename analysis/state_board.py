"""市场状态盯盘页：把 `_state_regime.json` 渲染成一页 HTML。

设计约束：
- 一屏看完（1440×900 不滚动），主图是九档状态表，当前位置一眼可见。
- 纯静态，无 CDN、无 JS 依赖（SVG + 原生 <title> tooltip），双击可开。
- 红涨绿跌（A 股惯例）；沪深300 单独一色，因为等权指数不可交易。
- 每次运行重新读数据、重新算个股轨迹，输出覆盖 `reports/state-board.html`。

用法：
    python analysis/state_board.py
    python analysis/state_board.py --open
"""
from __future__ import annotations

import argparse
import glob
import json
import webbrowser
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SRC = Path(__file__).with_name("_state_regime.json")
OUT = ROOT / "reports" / "state-board.html"

C_RED = "#c8342f"
C_GREEN = "#1a7f4b"
C_BLUE = "#2f6fb3"
C_INK = "#17171a"
C_MUTED = "#6b6b73"
C_LINE = "#e3e3e6"
C_BG = "#f6f6f4"
C_CARD = "#ffffff"
C_BAND = "#efeeea"
C_NOW = "#d9720a"


def zone_label(z: str) -> str:
    lo, hi = (float(x) for x in z.split("-"))
    return f"{lo*100:.0f}–{min(hi*100,100):.0f}"


def _f(x: float, nd: int = 2, sign: bool = True) -> str:
    if x is None or not np.isfinite(x):
        return "—"
    return f"{x*100:+.{nd}f}%" if sign else f"{x*100:.{nd}f}%"


def svg_zones(zones: list[dict], cur: dict) -> str:
    W, H = 1320, 246
    L, R, T, B = 62, 18, 26, 46
    pw, ph = W - L - R, H - T - B
    n = len(zones)
    step = pw / n
    vmax, vmin = 0.046, -0.008
    def y(v): return T + (vmax - v) / (vmax - vmin) * ph

    parts = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="广度九档未来20日收益">']
    # 零期望带 20%-50%（第 4-7 档，索引 3..6）
    x0 = L + 3 * step; x1 = L + 7 * step
    parts.append(f'<rect x="{x0:.1f}" y="{T}" width="{x1-x0:.1f}" height="{ph}" fill="{C_BAND}" opacity=".55"/>')
    parts.append(f'<text x="{(x0+x1)/2:.1f}" y="{T-8}" text-anchor="middle" font-size="11" fill="{C_MUTED}">'
                 f'中间段 20–50% · 34.6% 时间 · 期望仅为两端的 1/5</text>')
    # 网格
    for v in (0, .01, .02, .03, .04):
        yy = y(v)
        parts.append(f'<line x1="{L}" y1="{yy:.1f}" x2="{W-R}" y2="{yy:.1f}" stroke="{C_LINE}" stroke-width="1"/>')
        parts.append(f'<text x="{L-8}" y="{yy+4:.1f}" text-anchor="end" font-size="11" fill="{C_MUTED}">'
                     f'{v*100:.0f}%</text>')
    # 柱
    bw = step * 0.30
    for i, z in enumerate(zones):
        cx = L + (i + .5) * step
        for k, (key, col, off) in enumerate((("ew20", C_RED if z["ew20"] >= 0 else C_GREEN, -bw*0.56),
                                             ("hs20", C_BLUE, bw*0.56))):
            v = z[key]
            yy = y(v); y0 = y(0)
            h = abs(y0 - yy)
            x = cx + off - bw/2
            tip = (f'{z["zone"]}  n={z["n"]}  {z["share"]*100:.0f}% 时间\n'
                   f'等权 20 日 {_f(z["ew20"])} · 命中 {z["hit"]*100:.0f}%\n'
                   f'沪深300 {_f(z["hs20"])} · 命中 {z["hit_hs"]*100:.0f}%\n'
                   f'MDD 中位 {_f(z["mdd_median"],1)} · p05 {_f(z["mdd_p05"],1)}')
            op = "1" if key == "ew20" else ".85"
            parts.append(f'<rect x="{x:.1f}" y="{min(yy,y0):.1f}" width="{bw:.1f}" height="{max(h,2):.1f}" '
                         f'fill="{col}" opacity="{op}" rx="1.5"><title>{tip}</title></rect>')
            parts.append(f'<text x="{x+bw/2:.1f}" y="{min(yy,y0)-5:.1f}" text-anchor="middle" '
                         f'font-size="10" fill="{col}" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">'
                         f'{v*100:+.1f}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{H-26}" text-anchor="middle" font-size="11" fill="{C_INK}">'
                     f'{zone_label(z["zone"])}%</text>')
        parts.append(f'<text x="{cx:.1f}" y="{H-11}" text-anchor="middle" font-size="9.5" fill="{C_MUTED}">'
                     f'n={z["n"]}</text>')
    # 当前位置
    idx = next((i for i, z in enumerate(zones) if z["zone"] == cur["zone"]), None)
    if idx is not None:
        lo_, hi_ = (float(x) for x in cur["zone"].split("-"))
        cx = L + idx * step + (cur["above20"] - lo_) / (hi_ - lo_) * step
        parts.append(f'<line x1="{cx:.1f}" y1="{T-4}" x2="{cx:.1f}" y2="{T+ph}" stroke="{C_NOW}" '
                     f'stroke-width="1.6" stroke-dasharray="4 3"/>')
        parts.append(f'<circle cx="{cx:.1f}" cy="{T-4}" r="3.6" fill="{C_NOW}"/>')
        parts.append(f'<text x="{cx:.1f}" y="{T-12}" text-anchor="middle" font-size="11" font-weight="600" '
                     f'fill="{C_NOW}">当前 {cur["above20"]*100:.1f}%</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_share(zones: list[dict], cur: dict) -> str:
    W, H = 520, 112
    L, T = 0, 22
    pw, ph = W, 46
    parts = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="presentation">']
    x = L
    for z in zones:
        w = z["share"] * pw
        weak = z["ew20"] < 0.005
        col = "#cfccc3" if weak else "#e8e6df"
        parts.append(f'<rect x="{x:.1f}" y="{T}" width="{max(w-1,1):.1f}" height="{ph}" fill="{col}">'
                     f'<title>{zone_label(z["zone"])}% · {z["share"]*100:.0f}% 时间 · 20 日 {_f(z["ew20"])}</title></rect>')
        if w > 26:
            parts.append(f'<text x="{x+w/2:.1f}" y="{T+ph/2+4}" text-anchor="middle" font-size="9.5" '
                         f'fill="{C_MUTED if not weak else "#fff"}" font-weight="{500 if not weak else 600}">'
                         f'{z["share"]*100:.0f}%</text>')
        x += w
    parts.append(f'<text x="0" y="14" font-size="11" fill="{C_MUTED}">时间分布 · 灰=零期望带</text>')
    parts.append(f'<text x="0" y="{T+ph+22}" font-size="10.5" fill="{C_MUTED}">'
                 f'低位 &lt;20% 占 16.1% · 中间 20–50% 占 34.6% · 高位 ≥50% 占 48.6%</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_position() -> str:
    W, H = 520, 112
    L, R, T, B = 34, 8, 20, 30
    pw, ph = W - L - R, H - T - B
    pts = [(0, .15), (.15, .25), (.35, .15), (.50, .40), (.70, .65), (1.0, .65)]
    def X(v): return L + v * pw
    def Y(v): return T + (1 - v) * ph
    d = []
    for i, (x, y) in enumerate(pts):
        if i == 0: d.append(f"M {X(x):.1f} {Y(y):.1f}")
        else: d.append(f"L {X(x):.1f} {Y(pts[i-1][1]):.1f} L {X(x):.1f} {Y(y):.1f}")
    parts = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="presentation">']
    parts.append(f'<line x1="{L}" y1="{Y(0):.1f}" x2="{W-R}" y2="{Y(0):.1f}" stroke="{C_LINE}"/>')
    parts.append(f'<line x1="{L}" y1="{T}" x2="{L}" y2="{Y(0):.1f}" stroke="{C_LINE}"/>')
    parts.append(f'<path d="{" ".join(d)}" fill="none" stroke="{C_INK}" stroke-width="2"/>')
    for v in (0, .15, .35, .5, .7, 1.0):
        parts.append(f'<text x="{X(v):.1f}" y="{H-10}" text-anchor="middle" font-size="9.5" '
                     f'fill="{C_MUTED}">{v*100:.0f}%</text>')
    for v in (0, .5, 1.0):
        parts.append(f'<text x="{L-5}" y="{Y(v)+3:.1f}" text-anchor="end" font-size="9.5" '
                     f'fill="{C_MUTED}">{v*100:.0f}%</text>')
    parts.append(f'<rect x="{X(.35):.1f}" y="{T}" width="{X(.50)-X(.35):.1f}" height="{ph}" '
                 f'fill="{C_BAND}" opacity=".7"/>')
    parts.append(f'<text x="{(X(.35)+X(.50))/2:.1f}" y="{T+ph+13}" text-anchor="middle" font-size="9" '
                 f'fill="{C_MUTED}">零期望</text>')
    parts.append(f'<text x="0" y="12" font-size="11" fill="{C_MUTED}">仓位上限：低位试仓、中带不给、高位持有</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_cases(tracks: dict) -> str:
    W, H = 1320, 142
    L, R, T, B = 52, 16, 24, 30
    pw, ph = W - L - R, H - T - B
    def X(k): return L + (k + 10) / 20 * pw
    def Y(v): return T + (1 - v) * ph
    parts = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="presentation">']
    for v in (0, .25, .5, .75, 1.0):
        parts.append(f'<line x1="{L}" y1="{Y(v):.1f}" x2="{W-R}" y2="{Y(v):.1f}" stroke="{C_LINE}"/>')
        parts.append(f'<text x="{L-6}" y="{Y(v)+3:.1f}" text-anchor="end" font-size="9.5" fill="{C_MUTED}">'
                     f'{v*100:.0f}%</text>')
    parts.append(f'<line x1="{X(0)}" y1="{T}" x2="{X(0)}" y2="{T+ph}" stroke="{C_NOW}" '
                 f'stroke-width="1.2" stroke-dasharray="3 3"/>')
    parts.append(f'<text x="{X(0)+5}" y="{T+10}" font-size="10" fill="{C_NOW}">冲击日</text>')
    for k in (-10, -5, 0, 5, 10):
        parts.append(f'<text x="{X(k):.1f}" y="{H-8}" text-anchor="middle" font-size="9.5" fill="{C_MUTED}">'
                     f'{"T" if k==0 else f"T{k:+d}"}</text>')
    for key, col, label in (("2024_09", C_BLUE, "2024-09-24 高位落点"), ("2026_11", C_RED, "2026-11-27 低位落点")):
        arr = tracks.get(key) or []
        if not arr: continue
        d = " ".join(f"{'M' if i==0 else 'L'} {X(k):.1f} {Y(v):.1f}" for i, (k, v) in enumerate(arr))
        parts.append(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="2.2" stroke-linejoin="round"/>')
        k_last, v_last = arr[-1]
        parts.append(f'<circle cx="{X(k_last):.1f}" cy="{Y(v_last):.1f}" r="3.2" fill="{col}"/>')
        suffix = "（未发生）" if key == "2026_11" else ""
        right = k_last >= 8
        tx = X(k_last) - 7 if right else X(k_last) + 7
        anchor = "end" if right else "start"
        dy = -7 if key == "2024_09" else 12
        parts.append(f'<text x="{tx:.1f}" y="{Y(v_last)+dy:.1f}" text-anchor="{anchor}" font-size="10" '
                     f'fill="{col}">{label} {v_last*100:.0f}%{suffix}</text>')
    parts.append("</svg>")
    return "".join(parts)


def build_tracks() -> dict:
    p = pl.read_parquet(DATA / "regime_breadth" / "part.parquet").sort("date").to_pandas()
    p["date"] = pd.to_datetime(p["date"]); p = p.set_index("date")
    b = p["above20"].values
    out = {}
    for key, d0 in (("2024_09", "2024-09-24"), ("2026_11", "2026-11-27")):
        i = p.index.get_loc(pd.Timestamp(d0))
        pts = []
        for k in range(-10, 11):
            j = i + k
            if 0 <= j < len(b) and np.isfinite(b[j]):
                pts.append((k, float(b[j])))
        out[key] = pts
    d5 = b - np.r_[np.full(5, np.nan), b[:-5]]
    d20 = b - np.r_[np.full(20, np.nan), b[:-20]]
    return out, {"d5": float(d5[-1]), "d20": float(d20[-1])}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--open", action="store_true")
    args = ap.parse_args()

    d = json.loads(SRC.read_text(encoding="utf-8"))
    zones, cur = d["zones"], d["current"]
    tracks, extras = build_tracks()
    d5, d20 = extras["d5"], extras["d20"]
    v = cur["above20"]
    trend = ("急涨" if d5 > .05 else ("反弹" if d5 > .01 else ("回落" if d5 < -.03 else "横盘")))
    level = "低位" if v < .20 else ("中位" if v < .35 else ("高位" if v < .70 else "极高位"))
    state_word = level + trend

    def pos_cap(x, d):
        if x < .15: return (25, 35) if d > .05 else (10, 15)
        if x < .35: return (25, 25)
        if x < .50: return (10, 15)
        if x < .70: return (35, 40)
        return (60, 70)

    pos_lo, pos_hi = pos_cap(v, d5)
    zrow = next((z for z in zones if z["zone"] == cur["zone"]), None)

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>市场状态 · {cur['date']}</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{background:{C_BG};color:{C_INK};font:14px/1.5 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased;padding:16px 22px 12px}}
.wrap{{max-width:1400px;margin:0 auto}}
.num{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-variant-numeric:tabular-nums}}
header{{display:flex;align-items:baseline;justify-content:space-between;gap:14px;margin-bottom:14px}}
h1{{font-size:17px;font-weight:600;letter-spacing:-.01em}}
.sub{{font-size:11.5px;color:{C_MUTED}}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:9px;margin-bottom:9px}}
.kpi{{background:{C_CARD};border:1px solid {C_LINE};border-radius:7px;padding:9px 12px}}
.kpi .k{{font-size:11px;color:{C_MUTED};letter-spacing:.03em}}
.kpi .v{{font-size:23px;font-weight:600;line-height:1.25;margin-top:2px}}
.kpi .d{{font-size:11px;color:{C_MUTED};margin-top:1px}}
.card{{background:{C_CARD};border:1px solid {C_LINE};border-radius:7px;padding:9px 12px 3px}}
.row{{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:10px}}
.cap{{font-size:11px;color:{C_MUTED};margin-bottom:6px;letter-spacing:.03em}}
.grid2{{display:grid;grid-template-columns:1.15fr 1fr;gap:10px;margin-top:10px}}
.plan{{background:{C_CARD};border:1px solid {C_LINE};border-radius:7px;padding:9px 13px}}
.plan table{{width:100%;border-collapse:collapse;font-size:12px}}
.plan td{{padding:3px 0;vertical-align:top}}
.plan td:first-child{{color:{C_MUTED};width:58px}}
.tag{{display:inline-block;font-size:11px;padding:1px 7px;border-radius:4px;background:#f1f0ec;color:#4a4a52}}
footer{{margin-top:9px;font-size:11px;color:{C_MUTED};display:flex;justify-content:space-between;gap:12px}}
.hl{{color:{C_NOW};font-weight:600}}
</style></head><body><div class="wrap">

<header>
  <div><h1>市场状态</h1>
  <div class="sub">数据截止 {cur['date']} 收盘 · 全 A 等权广度（MA20 上方占比）· {d['n_days']:,} 个交易日</div></div>
  <div class="sub num">生成 {pd.Timestamp.now().strftime('%Y-%m-%d %H:%M')}</div>
</header>

<div class="kpis">
  <div class="kpi"><div class="k">广度</div>
    <div class="v num" style="color:{C_NOW}">{cur['above20']*100:.1f}%</div>
    <div class="d">5 日 <span class="num">{d5*100:+.1f}pp</span> · 20 日 <span class="num">{d20*100:+.1f}pp</span> · {state_word}</div></div>
  <div class="kpi"><div class="k">同档 20 日（沪深300）</div>
    <div class="v num" style="color:{C_RED if (zrow or {}).get('hs20',0)>=0 else C_GREEN}">{_f((zrow or {}).get('hs20',0))}</div>
    <div class="d">命中 {(zrow or {}).get('hit',0)*100:.0f}% · MDD 中位 {_f((zrow or {}).get('mdd_median',0),1)}</div></div>
  <div class="kpi"><div class="k">建议仓位</div>
    <div class="v num">{pos_lo}%{"–"+str(pos_hi)+"%" if pos_hi != pos_lo else ""}</div>
    <div class="d">中间段下沿，等确认</div></div>
  <div class="kpi"><div class="k">中间段</div>
    <div class="v num">20–50%</div>
    <div class="d">占 34.6% 时间 · 期望 0.0%–1.1%（两端 3.3%–3.9%）</div></div>
</div>

<div class="card">
  <div class="cap">当日广度 → 未来 20 日收益 · 左柱等权、右柱沪深300 · 悬停看样本数/命中/回撤</div>
  {svg_zones(zones, cur)}
</div>

<div class="grid2">
  <div class="card">{svg_share(zones, cur)}</div>
  <div class="card">{svg_position()}</div>
</div>

<div class="card" style="margin-top:10px">
  <div class="cap">两条路：高位落点 vs 低位落点 · 60 日期望几乎相同（+8.09% vs +8.27%）</div>
  {svg_cases(tracks)}
</div>

<div class="plan" style="margin-top:10px">
  <table>
    <tr><td>升级</td><td>广度连续 3 日 ≥35% → 加到 50–70%　<span class="tag">高位 ≥70% 不因“涨多了”减仓</span></td></tr>
    <tr><td>降级</td><td>跌破 15% 清仓；35–50% 不给仓（期望近零）；止损 沪深300 收盘 &lt; 3883.8（−4.4%）</td></tr>
    <tr><td>不要做</td><td>日频按广度调仓：年换手 16.8×，双边 20bp 就把 CAGR 打到 0.8%</td></tr>
  </table>
</div>

<footer>
  <div>重生成：<span class="num">backend/.venv/Scripts/python.exe analysis/state_board.py</span></div>
  <div>来源 <span class="num">_state_regime.py</span> · 预注册见文件头 · 2026-11-27 为前瞻判断</div>
</footer>
</div></body></html>"""

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html, encoding="utf-8")
    print(f"written {OUT}  ({OUT.stat().st_size/1024:.1f} KB)")
    if args.open:
        webbrowser.open(OUT.as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
