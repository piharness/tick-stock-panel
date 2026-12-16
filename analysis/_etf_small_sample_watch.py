"""ETF 观察池报告生成（手动/按需）——计算唯一实现在 backend，本脚本只写 docs 报告。

v3 口径（2026-12-15，历史基线 + 证据分层）的唯一实现在
`backend/app/services/etf_signal_snapshot.py`（`/etf-signals` 页面快照与
`GET /api/etf-signals` 同源）；共享口径（池/主题/合成 K 线/生命周期）在
`backend/app/services/etf_theme_core.py`；历史基线由
`analysis/_etf_k3_baseline.py` 重建到 `backend/app/services/etf_k3_baseline.json`。

本脚本 = 同一份 `build_snapshot("data")` + `write_doc`（Markdown 报告，按运行日期
命名）。页面在 `/etf-signals`；要 12-16 的买点，等收盘数据入库后重跑本脚本或直接
刷新页面。

产出：docs/etf-small-sample-watch-YYYYMMDD.md
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "analysis"))

from app.services import etf_signal_snapshot as es

RUN_DATE = datetime.now().strftime("%Y%m%d")
OUT_DOC = ROOT / "docs" / f"etf-small-sample-watch-{RUN_DATE}.md"
TIER_ORDER = es.TIER_ORDER


def _fmt(v, d=2):
    return "—" if v is None else f"{v:+.{d}f}%"


def _num(v, d=2):
    return "—" if v is None else f"{v:.{d}f}"


def _bl_cell(bl: dict | None) -> str:
    if not bl:
        return "基线缺"
    st = ""
    if bl.get("state_mean_pct") is not None:
        st = f"；当前态 {bl['state_mean_pct']:+.2f}%"
        if bl.get("state_t") is not None:
            st += f"(t{bl['state_t']:.1f})"
    t = "—" if bl["t"] is None else f"{bl['t']:.1f}"
    p10 = "" if bl.get("p10_pct") is None else f" / p10 {bl['p10_pct']:+.2f}%"
    net = "" if bl.get("net_mean_pct") is None else f" / 净 {bl['net_mean_pct']:+.2f}%"
    return (f"{bl['mean_pct']:+.2f}% / t{t}{p10}{net} "
            f"(n{bl['n']}/{bl['days']}日, 轮次正 {bl['pos_cycles']}/{bl['n_cycles']}{st})")


def _signal_row(r: dict) -> str:
    ex = r["exec"]
    rec = r["recent"]
    return (
        f"| {r['theme']} → {ex['name']} {ex['symbol']} | {r['pattern_cn']} H{r['horizon']} | "
        f"{_fmt(rec['mean_pct'])} / {_fmt(rec['median_pct'])} / t{rec['t']} / p10 {_fmt(rec.get('p10_pct'))} / 净 {_fmt(rec.get('net_mean_pct'))} "
        f"({rec['n']}/{rec['days']}日/{rec['themes_n']}主题) | "
        f"{_fmt(rec['h1_pct'])}({rec['h1_days']}) / {_fmt(rec['h2_pct'])}({rec['h2_days']}) | "
        f"{_bl_cell(r['baseline'])} | {r['matured_through']} | "
        f"{ex['close']:.3f} | {ex['amount_yi']:.2f} / {_num(ex['amt20_yi'])} | "
        f"{','.join(r['reasons'])} |"
    )


SIGNAL_HEADER = (
    "| 主题 → 执行 ETF | 形态 | 近3月 均超额/中位/t/p10/净 (n/日/主题数) | 前半(日) / 后半(日) | "
    "历史基线 均超额/t/p10/净 (n/日, 轮次正, 当前态) | 已成熟至 | 执行ETF收盘 | 最新额/20日均额(亿) | 原因 |"
)
SIGNAL_SEP = "|---|---|---:|---:|---|---|---:|---|---|"


def write_doc(out: dict) -> None:
    L: list[str] = []
    L.append(f"# 成交额 > 1 亿股票型 ETF × 小样本超额观察池（主题合成信号 v3，"
             f"{out['run_date'][:4]}-{out['run_date'][4:6]}-{out['run_date'][6:]}）")
    L.append("")
    L.append(f"**数据日**：{out['as_of']} 收盘（最新完整日线）　**窗口**：{out['window']['start']} → "
             f"{out['window']['end']}（{out['window']['trading_days']} 个交易日，按 H 有不同成熟截止）")
    L.append(f"**池**：最新日成交额 > 1 亿的股票型 ETF，**{out['universe_count']} 只 / {out['theme_count']} 个主题**"
             f"（宽基 {out['category_count'].get('broad', 0)} · 行业主题 {out['category_count'].get('sector', 0)}；"
             f"纳入红利/银行/黄金股，剔除债/货币/商品/跨境）")
    lc = out["lifecycle"]
    bl = out["baseline"]
    status_cn = {"aligned": "已对齐窗口前一日", "overlap": "⚠ 与窗口重叠",
                 "gap": "⚠ 与窗口之间有缺口", "missing": "⚠ 基线缺失"}.get(
                     bl.get("status") or ("aligned" if bl.get("aligned") else "overlap"), "⚠ 未对齐")
    L.append(f"**当前生命周期**：上证 #{lc['cycle']} {lc['state']}　**历史基线**：{bl.get('cutoff')} 截止"
             f"（{status_cn}，{bl.get('start') or '2013-01-01'} 起 "
             f"完整轮次 {'/'.join(map(str, bl.get('complete_cycles') or []))}，"
             f"受测格 {bl.get('tested_cells')}）")
    L.append("")
    L.append("> **页面**：本报告已接入 TSP `/etf-signals`（`GET /api/etf-signals`，同一份快照）。"
             "**v3 口径**：池/信号对象/执行载体/基准（point-in-time 当日 >1亿；主题合成 K 线；"
             "最新日 >1亿成员中 20 日均额最大者执行；同类别留一法基准）。**历史基线与证据分层**：")
    L.append("> - **可执行信号** = 近 3 月双门槛（n∈[3,30]、事件日≥2、mean>0、前/后半段均有事件且 half2>0）"
             "**且**历史基线确认——全样本路径：基线 mean>0、t≥2.0、median>0、n≥200、事件日≥50、完整轮次正≥60%；"
             "或当前状态路径：基线当前态 mean>0、t≥2.0、状态事件日≥60（当前态见页头）。")
    L.append("> - **候选观察** = 近 3 月双门槛但历史证据不足/缺失（原因码见行尾）；**观察** = 近 3 月为正但后半段未确认；"
             "**回避候选** = 近 3 月为负（后半段≤0）且历史显著负（t≤−2），或近期强负（n≥8、日≥3、t≤−1.5）。")
    L.append(f"> - 多重检验：{out['baseline'].get('tested_cells')} 个受测格（151 形态 × 2 类别 × 4 持有期），"
             "t≥2.0 为启发式加严，未做正式 FDR。基线由 `analysis/_etf_k3_baseline.py` 构建"
             f"（{out['baseline'].get('start') or '2013-01-01'} 起、截止窗口前一日、成交额用 volume×close 代理）。")
    L.append("> - 这是研究观察工具，不是投资建议；未扣成本（15bp 往返请自减 0.15pp）。")
    L.append("")

    tier_desc = {
        "executable": "## 1. 可执行信号（近3月双门槛 × 历史基线确认）",
        "candidate": "## 2. 候选观察（近3月双门槛，历史证据不足/缺失——小样本 alpha 待前向验证）",
        "watch": "## 3. 观察（近3月为正，但后半段未确认或某一半段无事件）",
        "avoid": "## 4. 回避候选（近3月为负 × 历史显著负，或近期强负）",
    }
    for tier in TIER_ORDER:
        L.append(tier_desc[tier])
        L.append("")
        rows = out["signals"][tier]
        if rows:
            L.append(SIGNAL_HEADER)
            L.append(SIGNAL_SEP)
            for r in rows:
                L.append(_signal_row(r))
            if tier == "executable":
                L.append("")
                L.append("> 同一形态×H 命中多个主题时，多行共享同一组近3月池化统计与同一基线格"
                         "（同类别），行的差别只在执行载体；请把它们当作同一信号的多个可买载体。")
        else:
            L.append("无。")
        L.append("")

    L.append("## 5. 全部成交额 > 1 亿股票型 ETF（★ 该主题执行载体 = 20 日均额最大）")
    L.append("")
    L.append("| 代码 | 名称 | 主题 | 类型 | 收盘 | 当日涨跌 | 当日成交额(亿) | 20日均额(亿) | 说明 |")
    L.append("|---|---|---|---|---:|---:|---:|---:|---|")
    for x in sorted(out["listing"], key=lambda x: (-x["amount_yi"], x["symbol"])):
        mark = "★" if x["is_exec"] else ""
        notes = []
        if x["insufficient_history"]:
            notes.append("历史不足21日")
        if not x["in_adj"]:
            notes.append("不在拆分复权表")
        if x["bars"] < 20:
            notes.append(f"仅{x['bars']}根")
        L.append(
            f"| {x['symbol']} | {x['name']}{mark} | {x['theme']} | {x['category']} | {x['close']:.3f} | "
            f"{_fmt(x['change_pct'])} | {x['amount_yi']:.2f} | {_num(x['amt20_yi'])} | {'；'.join(notes)} |"
        )
    L.append("")
    L.append("> 说明：`20日均额` 按最近 20 个交易日成交额之和 ÷ 20 计，缺失日按 0；"
             "因此上市不足 20 日的新 ETF 不会被单日冲量抬成代表。")
    L.append("")
    L.append("## 6. 口径、风险与维护")
    L.append("")
    L.append("- **分层规则（唯一来源：`backend/app/services/etf_signal_snapshot.py::classify` + "
             "门槛常量）**：可执行信号要求近 3 月双门槛与历史基线（全样本路径 t≥2.0/中位>0/n≥200/"
             "日≥50/轮次正≥60%，或当前态路径 t≥2.0/状态日≥60）同时成立；"
             "候选观察是只有近 3 月证据的格子——按「未被充分证明的小样本可能才是 alpha 来源」的思路保留并跟踪，"
             "但不构成买点；回避候选用于风险规避。")
    L.append("- **历史基线**：2013-01 起 " + str(out["baseline"].get("history_days") or "—") +
             " 个交易日 × " + str(out["baseline"].get("kept_equity_in_adj") or "—") +
             " 只（拆分复权表内）股票型 ETF、"
             + str(out["baseline"].get("themes") or "—") + " 个主题；"
             "事件=主题-日，基准同日同类别留一法；成交额用 `volume×close` 代理（与真实成交额 31.4 万样本"
             "中位比 1.0002）；完整轮次 "
             + "/".join(map(str, out["baseline"].get("complete_cycles") or []))
             + "（当前进行中轮/早期尾部只进全样本与 cycles，不计入轮次正分母）。"
             "基线为慢变量，窗口前进后重跑 `analysis/_etf_k3_baseline.py`"
             "（产出 `backend/app/services/etf_k3_baseline.json`）。")
    L.append("- **成熟度**：H=3/5/10/20 的统计分别只到各自 `t+H` 已走完的信号日（表内`已成熟至`列）；"
             "H20 实际覆盖约 09-10 ~ 11-16。")
    L.append("- **统计口径**：近 3 月统计与基线均为主题事件的横截面池化（不是单主题自身历史）；"
             "同一形态×H 的多主题行共享统计。")
    L.append("- **日期**：最新完整日线截至 " + out["as_of"] + "；按 t+1 开盘规则，本报告的「下一交易日」为次日开盘；"
             "如需更新买点，等最新收盘数据入库后重跑本脚本或刷新 `/etf-signals` 页面。")
    dq = out["data_quality"]
    L.append(
        f"- **复权/数据**：优先 `data/etf_lifecycle/daily_adj.parquet` **拆分前复权 OHLC（不含分红）**；不在该表的新 ETF 用"
        f" `kline_etf_enriched` 原始 OHLC（本窗口非复权成员 >25% 跳变 {dq.get('non_adj_extreme_ret', 0)} 次；"
        f"其中 {dq['non_adj_in_pool']} 只仍在最新 >1 亿池，表内标「不在拆分复权表」）；黄金股 ETF 已按股票型纳入。"
    )
    L.append("- **维护**（无定时任务）：")
    L.append("```bash")
    L.append("# 1) 重建历史基线（窗口前进后、或数据大修后）")
    L.append("backend/.venv/Scripts/python.exe analysis/_etf_k3_baseline.py")
    L.append("# 2) 重跑观察池（本脚本写 Markdown 报告；页面走 GET /api/etf-signals 按需算）")
    L.append("backend/.venv/Scripts/python.exe analysis/_etf_small_sample_watch.py")
    L.append("```")
    L.append("")
    OUT_DOC.write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    out = es.build_snapshot(ROOT / "data")
    out["run_date"] = RUN_DATE
    write_doc(out)
    print(json.dumps({
        "as_of": out["as_of"], "lifecycle": out["lifecycle"],
        "baseline_cutoff": out["baseline"].get("cutoff"), "aligned": out["baseline"]["aligned"],
        "universe": out["universe_count"], "themes": out["theme_count"],
        "tiers": {t: len(v) for t, v in out["signals"].items()},
        "doc": OUT_DOC.relative_to(ROOT).as_posix(),
    }, ensure_ascii=False, indent=1))
