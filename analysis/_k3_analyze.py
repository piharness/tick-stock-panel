"""把 results_long.parquet 汇总成报告用的表格与候选清单。

产物（data/.scratch/k3/）
  summary_wide.pkl        pattern×board×horizon 宽表（含近两轮/当前轮/当前状态格）
  report_tables.md        报告表格（数字不手抄）
  candidates.json         分层候选清单（正向稳健/当前状态/状态轮动/反向/小样本）
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / "data" / ".scratch" / "k3"
BOARD_NAMES = ("主板", "创业板", "科创板", "北交所")
STATE_CN = {"uptrend": "上行", "top_forming": "顶部形成", "downtrend": "下行",
            "bottom_forming": "底部形成", "range": "区间"}
COST = 0.0015  # 单次往返摩擦的保守假设（佣金+印花税+滑点），报告里同时给毛值与扣费后


def pct(v, d=2):
    if v is None or (isinstance(v, float) and not np.isfinite(v)):
        return "—"
    return f"{v*100:+.{d}f}"


def build_wide(res: pl.DataFrame) -> pd.DataFrame:
    base = res.filter(pl.col("level") == "board").to_pandas()
    cyc = res.filter(pl.col("level") == "cycle").to_pandas()
    cell = res.filter((pl.col("level") == "cell") & (pl.col("cycle") == 20) &
                      (pl.col("state") == "top_forming")).to_pandas()
    state_tf = res.filter((pl.col("level") == "state") & (pl.col("state") == "top_forming")).to_pandas()
    key = ["code", "board", "horizon"]
    b = base.set_index(key)[["family", "cn", "n", "n_days", "n_stocks",
                             "mean_exc", "median_exc", "t_day"]]
    rc = cyc[cyc["cycle"].isin([19, 20])].copy()
    recent = rc.groupby(key).apply(lambda x: pd.Series({
        "recent_mean": np.average(x["mean_exc"], weights=x["n_days"]),
        "recent_n": x["n"].sum(), "recent_days": x["n_days"].sum(),
        "c19_mean": x.loc[x["cycle"] == 19, "mean_exc"].mean() if (x["cycle"] == 19).any() else np.nan,
        "c20_mean": x.loc[x["cycle"] == 20, "mean_exc"].mean() if (x["cycle"] == 20).any() else np.nan,
    }), include_groups=False).reset_index()
    out = b.reset_index().merge(recent, on=key, how="left")
    cc = cell.set_index(key)[["mean_exc", "n", "n_days", "median_exc", "t_day"]].rename(
        columns={"mean_exc": "ctf_mean", "n": "ctf_n", "n_days": "ctf_days",
                 "median_exc": "ctf_med", "t_day": "ctf_t"})
    st = state_tf.set_index(key)[["mean_exc", "n", "n_days", "t_day"]].rename(
        columns={"mean_exc": "tf_mean", "n": "tf_n", "n_days": "tf_days", "t_day": "tf_t"})
    out = out.merge(cc, on=key, how="left").merge(st, on=key, how="left")
    full = cyc[cyc["cycle"].between(14, 20)]
    pc = full.assign(pos=full["mean_exc"] > 0).groupby(key).agg(
        pos_cycles=("pos", "sum"), n_cycles=("pos", "size")).reset_index()
    out = out.merge(pc, on=key, how="left")
    out["neg_cycles"] = out["n_cycles"] - out["pos_cycles"]
    out["net15"] = out["mean_exc"] - COST
    return out


def build_state_consistency(res: pl.DataFrame) -> pd.DataFrame:
    cell = res.filter(pl.col("level") == "cell").to_pandas()
    rows = []
    for (code, board, h, state), grp in cell.groupby(["code", "board", "horizon", "state"]):
        full = grp[grp.cycle.between(14, 20)]
        valid = full[full.n_days >= 5]
        ncy = len(valid)
        pos = int((valid.mean_exc > 0).sum()) if ncy else 0
        def get(c, col, grp=grp):
            x = grp[grp.cycle == c]
            return x[col].iloc[0] if len(x) else (np.nan if col == "mean_exc" else 0)
        rows.append((code, board, h, state, ncy, pos,
                     get(19, "mean_exc"), get(19, "n"), get(19, "n_days"),
                     get(20, "mean_exc"), get(20, "n"), get(20, "n_days")))
    sc = pd.DataFrame(rows, columns=["code", "board", "horizon", "state", "ncy", "pos_s",
                                     "c19_mean", "c19_n", "c19_days",
                                     "c20_mean", "c20_n", "c20_days"])
    st = res.filter(pl.col("level") == "state").to_pandas()
    s = st.merge(sc, on=["code", "board", "horizon", "state"], how="left")
    s["pos_ratio"] = s["pos_s"] / s["ncy"].replace(0, np.nan)
    return s


def fmt_table(rows: list[dict], cols: list[tuple[str, str, str]]) -> str:
    """cols: (key, header, fmt) fmt in pct,gap,int,str. 去空格列名。"""
    head = "| " + " | ".join(h for _, h, _ in cols) + " |"
    align = "|" + "|".join("---" if f in ("str", "code") else "---:" for _, _, f in cols) + "|"
    lines = [head, align]
    for r in rows:
        cells = []
        for k, _, f in cols:
            v = r.get(k)
            if f == "pct":
                cells.append(pct(v))
            elif f == "pct1":
                cells.append(pct(v, 1))
            elif f == "bp":
                cells.append("—" if v is None or not np.isfinite(v) else f"{v*10000:+.1f}")
            elif f == "int":
                cells.append("—" if v is None or (isinstance(v, float) and not np.isfinite(v)) else str(int(v)))
            elif f in ("x", "t"):
                cells.append("—" if v is None or not np.isfinite(v) else f"{v:.1f}")
            else:
                cells.append("—" if v is None or (isinstance(v, float) and not np.isfinite(v)) else str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main() -> None:
    res = pl.read_parquet(SCRATCH / "results_long.parquet")
    meta = json.loads((SCRATCH / "run_meta.json").read_text(encoding="utf-8"))
    wide = build_wide(res)
    wide.to_pickle(SCRATCH / "summary_wide.pkl")
    W = wide
    st = build_state_consistency(res)
    st.to_pickle(SCRATCH / "state_wide.pkl")
    L: list[str] = []
    cand: dict = {"cost_roundtrip": COST}

    # ---------- 经典组合 主板 H5/H20 全样本 ----------
    c = W[(W.family == "classic") & (W.board == 0) & (W.horizon.isin([5, 20]))]
    rows = []
    for cn in sorted(c.cn.unique()):
        g = c[c.cn == cn]
        r5 = g[g.horizon == 5].iloc[0]
        r20 = g[g.horizon == 20].iloc[0]
        rows.append({
            "cn": cn, "h5": r5.mean_exc, "h5n": r5.n, "h5t": r5.t_day,
            "h20": r20.mean_exc, "h20n": r20.n, "h20t": r20.t_day,
            "pos": int(r20.pos_cycles), "neg": int(r20.neg_cycles),
            "c20h5": r5.c20_mean, "tfh5": r5.ctf_mean, "n5days": r5.n_days,
        })
    rows.sort(key=lambda x: x["h20"])
    L.append("### 表 A 经典组合 · 主板 · 全样本（H=5/20，毛超额，扣 0.15% 成本需减 15bp）\n")
    L.append(fmt_table(rows, [
        ("cn", "组合", "str"), ("h5", "H5超额%", "pct"), ("h5n", "H5 n", "int"),
        ("h5t", "H5 t", "t"), ("h20", "H20超额%", "pct"), ("h20n", "H20 n", "int"),
        ("h20t", "H20 t", "t"), ("pos", "轮次正", "int"), ("neg", "轮次负", "int"),
        ("c20h5", "本轮#20 H5", "pct"), ("tfh5", "当前态H5", "pct"),
    ]))
    L.append("")

    # ---------- 经典组合分板块 compact ----------
    rows = []
    c2 = W[(W.family == "classic") & (W.horizon.isin([5, 20]))]
    for cn in sorted(c2.cn.unique()):
        for b in range(4):
            g = c2[(c2.cn == cn) & (c2.board == b)]
            if g.empty:
                continue
            r5 = g[g.horizon == 5]
            r20 = g[g.horizon == 20]
            if r5.empty or r20.empty:
                continue
            r5, r20 = r5.iloc[0], r20.iloc[0]
            rows.append({
                "board": BOARD_NAMES[b], "cn": cn,
                "h5": r5.mean_exc, "h5n": r5.n, "h5t": r5.t_day,
                "h20": r20.mean_exc, "h20n": r20.n, "h20t": r20.t_day,
                "pos": int(r20.pos_cycles), "ncy": int(r20.n_cycles),
            })
    L.append("### 表 B 经典组合 · 分板块（H=5/20，全样本）\n")
    L.append(fmt_table(rows, [
        ("board", "板块", "str"), ("cn", "组合", "str"),
        ("h5", "H5%", "pct"), ("h5n", "n", "int"), ("h5t", "t", "t"),
        ("h20", "H20%", "pct"), ("h20n", "n", "int"), ("h20t", "t", "t"),
        ("pos", "轮次正", "int"), ("ncy", "轮次数", "int"),
    ]))
    L.append("")

    # ---------- 经典组合 主板 状态 H20/H5 ----------
    for h in (5, 20):
        rows = []
        for cn in sorted(c2.cn.unique()):
            g = W[(W.family == "classic") & (W.board == 0) & (W.horizon == h) & (W.cn == cn)]
            if g.empty:
                continue
            r = {"cn": cn}
            for s in ("uptrend", "top_forming", "downtrend", "bottom_forming"):
                x = st[(st.family == "classic") & (st.board == 0) & (st.horizon == h) &
                       (st.cn == cn) & (st.state == s)]
                r[s] = x.mean_exc.iloc[0] if len(x) else np.nan
                r[s + "_n"] = int(x.n.iloc[0]) if len(x) else 0
            rows.append(r)
        rows.sort(key=lambda x: x["top_forming"] if np.isfinite(x["top_forming"]) else -9)
        L.append(f"### 表 C{h} 经典组合 · 主板 · 轮内状态（H={h}，毛超额%）\n")
        L.append(fmt_table(rows, [
            ("cn", "组合", "str"), ("uptrend", "上行", "pct"), ("top_forming", "顶部形成", "pct"),
            ("downtrend", "下行", "pct"), ("bottom_forming", "底部形成", "pct"),
            ("top_forming_n", "顶部形成 n", "int"),
        ]))
        L.append("")

    # ---------- 正向全样本稳健候选 ----------
    c_pos = W[(W.mean_exc > 0) & (W.n_days >= 100) & (W.n >= 500) & (W.t_day >= 2.0) &
              (W.pos_cycles >= 0.6 * W.n_cycles) & (W.recent_mean > 0) & (W.c20_mean > 0)].copy()
    c_pos = c_pos.sort_values(["board", "horizon", "mean_exc"], ascending=[True, True, False])
    cand["positive_robust"] = c_pos.to_dict("records")
    top_pos = c_pos[~c_pos.board.isin([2, 3])].sort_values(["board", "horizon", "mean_exc"], ascending=[True, True, False])
    rows = [{
        "board": BOARD_NAMES[int(r.board)], "h": int(r.horizon), "fam": r.family,
        "cn": r.cn, "n": int(r.n), "days": int(r.n_days), "mean": r.mean_exc,
        "med": r.median_exc, "t": r.t_day, "net": r.net15,
        "pos": f"{int(r.pos_cycles)}/{int(r.n_cycles)}",
        "recent": r.recent_mean, "c20": r.c20_mean,
    } for r in top_pos.itertuples()]
    L.append("### 表 D 正向全样本稳健候选（主板/创业板；n≥500、日聚类 t≥2、轮次正≥60%、近两轮与本轮均正）\n")
    L.append(fmt_table(rows, [
        ("board", "板块", "str"), ("h", "H", "int"), ("cn", "组合", "str"), ("n", "n", "int"),
        ("days", "事件日", "int"), ("mean", "毛超额%", "pct"), ("net", "扣15bp后%", "pct"),
        ("med", "日中位%", "pct"), ("t", "t_day", "t"), ("pos", "轮次正", "str"),
        ("recent", "#19+#20", "pct"), ("c20", "#20", "pct"),
    ]))
    L.append("")

    # ---------- 当前状态 top_forming 候选 ----------
    cur_state = st[(st.board.isin([0, 1])) & (st.state == "top_forming") & (st.mean_exc > 0) & (st.n >= 500) &
                   (st.n_days >= 50) & (st.t_day >= 1.5) & (st.pos_ratio >= 0.6) &
                   (st.c19_mean > 0) & (st.c20_mean > 0)].copy()
    cur_state = cur_state.sort_values(["board", "horizon", "mean_exc"], ascending=[True, True, False])
    cand["current_state"] = cur_state.to_dict("records")
    rows = [{
        "board": BOARD_NAMES[int(r.board)], "h": int(r.horizon), "fam": r.family, "cn": r.cn,
        "n": int(r.n), "days": int(r.n_days), "mean": r.mean_exc, "net": r.mean_exc - COST,
        "med": r.median_exc, "t": r.t_day, "pos": f"{int(r.pos_s)}/{int(r.ncy)}",
        "c19": r.c19_mean, "c20": r.c20_mean, "c20n": int(r.c20_n),
    } for r in cur_state.itertuples()]
    L.append("### 表 E 当前状态（顶部形成）稳健候选（state 汇总 n≥500、t≥1.5、状态内逐轮正≥60%、#19 与 #20 状态格均正）\n")
    L.append(fmt_table(rows, [
        ("board", "板块", "str"), ("h", "H", "int"), ("fam", "层", "str"), ("cn", "组合", "str"),
        ("n", "n", "int"), ("days", "事件日", "int"), ("mean", "毛超额%", "pct"),
        ("net", "扣15bp%", "pct"), ("med", "中位%", "pct"), ("t", "t_day", "t"),
        ("pos", "状态轮次正", "str"), ("c19", "#19 态格", "pct"), ("c20", "#20 态格", "pct"),
        ("c20n", "#20 n", "int"),
    ]))
    L.append("")

    # ---------- 状态轮动（非当前态） ----------
    rot = st[(st.board.isin([0, 1])) & (st.state != "top_forming") & (st.mean_exc > 0) & (st.n >= 500) &
             (st.n_days >= 50) & (st.t_day >= 2.0) & (st.pos_ratio >= 0.6) &
             (st.c20_mean > 0)].copy()
    rot = rot.sort_values(["board", "state", "horizon", "mean_exc"], ascending=[True, True, True, False])
    cand["state_rotation"] = rot.to_dict("records")
    rows = [{
        "board": BOARD_NAMES[int(r.board)], "state": STATE_CN[r.state], "h": int(r.horizon),
        "fam": r.family, "cn": r.cn, "n": int(r.n), "days": int(r.n_days),
        "mean": r.mean_exc, "med": r.median_exc, "t": r.t_day,
        "pos": f"{int(r.pos_s)}/{int(r.ncy)}", "c20": r.c20_mean, "c20n": int(r.c20_n),
    } for r in rot.itertuples()]
    L.append("### 表 F 轮内状态轮动清单（非当前态：t≥2、n≥500、状态内逐轮正≥60%、#20 同状态格为正）\n")
    L.append(fmt_table(rows, [
        ("board", "板块", "str"), ("state", "状态", "str"), ("h", "H", "int"), ("cn", "组合", "str"),
        ("n", "n", "int"), ("days", "事件日", "int"), ("mean", "毛超额%", "pct"),
        ("med", "中位%", "pct"), ("t", "t_day", "t"), ("pos", "状态轮次正", "str"),
        ("c20", "#20 态格", "pct"), ("c20n", "#20 n", "int"),
    ]))
    L.append("")

    # ---------- 反向稳健 ----------
    c_neg = W[(W.mean_exc < 0) & (W.n_days >= 100) & (W.n >= 500) & (W.t_day <= -2) &
              (W.neg_cycles >= 0.6 * W.n_cycles) & (W.recent_mean < 0) & (W.c20_mean < 0)].copy()
    c_neg = c_neg.sort_values(["board", "horizon", "mean_exc"])
    cand["negative_robust"] = c_neg.to_dict("records")
    rows = []
    for h in (5, 20):
        q = c_neg[(c_neg.board == 0) & (c_neg.horizon == h)].sort_values("mean_exc").head(8)
        for r in q.itertuples():
            rows.append({
                "h": h, "fam": r.family, "cn": r.cn, "n": int(r.n), "days": int(r.n_days),
                "mean": r.mean_exc, "med": r.median_exc, "t": r.t_day,
                "neg": f"{int(r.neg_cycles)}/{int(r.n_cycles)}", "recent": r.recent_mean,
                "c20": r.c20_mean,
            })
    L.append("### 表 G 反向/回避稳健清单（主板，H=5/20 各前 8；全样本负、t≤−2、逐轮负≥60%、近两轮与本轮均负）\n")
    L.append(fmt_table(rows, [
        ("h", "H", "int"), ("cn", "组合", "str"), ("n", "n", "int"), ("days", "事件日", "int"),
        ("mean", "毛超额%", "pct"), ("med", "中位%", "pct"), ("t", "t_day", "t"),
        ("neg", "轮次负", "str"), ("recent", "#19+#20", "pct"), ("c20", "#20", "pct"),
    ]))
    L.append("")

    # ---------- 小样本 / 小历史保留 ----------
    small = W[(W.n >= 20) & (W.n < 500) & (W.n_days >= 20) & (W.mean_exc > 0) &
              (W.median_exc > 0)].copy()
    small = small.sort_values(["board", "horizon", "mean_exc"], ascending=[True, True, False])
    cand["small_sample"] = small.to_dict("records")
    rows = [{
        "board": BOARD_NAMES[int(r.board)], "h": int(r.horizon), "fam": r.family, "cn": r.cn,
        "n": int(r.n), "days": int(r.n_days), "mean": r.mean_exc, "med": r.median_exc,
        "t": r.t_day, "recent": r.recent_mean, "c20": r.c20_mean, "c20n": int(r.ctf_n) if np.isfinite(r.ctf_n) else 0,
        "ncy": int(r.n_cycles),
    } for r in small.itertuples()]
    L.append("### 表 H 小样本正向保留（20≤n<500、事件日≥20、毛与日中位均为正；未做显著性筛选）\n")
    L.append(fmt_table(rows, [
        ("board", "板块", "str"), ("h", "H", "int"), ("cn", "组合", "str"), ("n", "n", "int"),
        ("days", "事件日", "int"), ("mean", "毛超额%", "pct"), ("med", "中位%", "pct"),
        ("t", "t_day", "t"), ("recent", "#19+#20", "pct"), ("c20", "#20", "pct"),
        ("ncy", "轮次数", "int"),
    ]))
    L.append("")

    # 小历史板块（科创/北交所）正向候选
    young = W[(W.board.isin([2, 3])) & (W.n >= 200) & (W.n_days >= 50) & (W.mean_exc > 0) &
              (W.t_day >= 1.5) & (W.recent_mean > 0) & (W.c20_mean > 0)].copy()
    young = young.sort_values(["board", "t_day"], ascending=[True, False]).groupby("board").head(10)
    cand["young_board"] = young.to_dict("records")
    rows = [{
        "board": BOARD_NAMES[int(r.board)], "h": int(r.horizon), "cn": r.cn, "n": int(r.n),
        "days": int(r.n_days), "mean": r.mean_exc, "net": r.net15, "med": r.median_exc,
        "t": r.t_day, "c19": r.c19_mean, "c20": r.c20_mean,
    } for r in young.itertuples()]
    L.append("### 表 I 小历史板块正向候选（科创板/北交所各 t 值前 10；仅 2 个完整生命周期轮次，全部标注为待验证）\n")
    L.append(fmt_table(rows, [
        ("board", "板块", "str"), ("h", "H", "int"), ("cn", "组合", "str"), ("n", "n", "int"),
        ("days", "事件日", "int"), ("mean", "毛超额%", "pct"), ("net", "扣15bp%", "pct"),
        ("med", "中位%", "pct"), ("t", "t_day", "t"), ("c19", "#19", "pct"), ("c20", "#20", "pct"),
    ]))
    L.append("")

    # 当前状态小样本格（经典，n<200）
    cur = res.filter((pl.col("level") == "cell") & (pl.col("cycle") == 20) &
                     (pl.col("state") == "top_forming") & (pl.col("family") == "classic") &
                     (pl.col("n") < 200) & (pl.col("mean_exc") > 0)).to_pandas()
    cur = cur.sort_values(["horizon", "board", "mean_exc"], ascending=[True, True, False])
    cand["current_small_cells"] = cur.to_dict("records")
    rows = [{
        "board": BOARD_NAMES[int(r.board)], "h": int(r.horizon), "cn": r.cn, "n": int(r.n),
        "days": int(r.n_days), "mean": r.mean_exc, "med": r.median_exc,
        "t": r.t_day if np.isfinite(r.t_day) else np.nan,
    } for r in cur.itertuples()]
    L.append("### 表 J 当前轮当前状态格 · 经典小样本正值（n<200，仅记录不构成结论）\n")
    L.append(fmt_table(rows, [
        ("board", "板块", "str"), ("h", "H", "int"), ("cn", "组合", "str"), ("n", "n", "int"),
        ("days", "事件日", "int"), ("mean", "毛超额%", "pct"), ("med", "中位%", "pct"), ("t", "t_day", "t"),
    ]))
    L.append("")

    # ---------- 逐轮演变 ----------
    cyc = res.filter(pl.col("level") == "cycle").to_pandas()
    picks = [
        ("red_three_soldiers", 5, "红三兵"), ("red_three_soldiers", 20, "红三兵"),
        ("three_up", 5, "三连阳"), ("bullish_cannon", 5, "多方炮"),
        ("three_gap_up", 5, "三空阳线"), ("inverted_three_up", 20, "倒三阳"),
        ("morning_star_nogap", 20, "早晨之星(无跳空)"),
        ("evening_star_nogap", 5, "黄昏之星(无跳空)"),
        ("g_143", 5, "小阳-大阴-小阴"), ("g_243", 5, "十字-大阴-小阴"),
        ("g_341", 5, "小阴-大阴-小阳"), ("g_141", 5, "小阳-大阴-小阳"),
        ("g_234", 5, "十字-小阴-大阴"),
    ]
    rows = []
    for code, h, label in picks:
        g = cyc[(cyc.code == code) & (cyc.board == 0) & (cyc.horizon == h)]
        if g.empty:
            continue
        r = {"cn": label, "h": h}
        for cno in range(13, 21):
            x = g[g.cycle == cno]
            r[str(cno)] = x.mean_exc.iloc[0] if len(x) else np.nan
        rows.append(r)
    L.append("### 表 K 逐轮演变（主板，每格为该轮毛超额%，#13 为左截断部分轮次）\n")
    L.append(fmt_table(rows, [
        ("cn", "组合", "str"), ("h", "H", "int"),
        *[(str(c), f"#{c}" + ("*" if c == 13 else ""), "pct") for c in range(13, 21)],
    ]))
    L.append("")

    # 轮次结构统计
    stats = {}
    for h in (5, 20):
        s = cyc[(cyc.board == 0) & (cyc.horizon == h) & (cyc.cycle.between(14, 20))]
        p = s.pivot_table(index=["code", "cn", "family"], columns="cycle", values="mean_exc").dropna()
        def spearman(x, y):
            return float(x.rank().corr(y.rank()))
        corrs = [spearman(p[a], p[b]) for a, b in zip([14, 15, 16, 17, 18, 19], [15, 16, 17, 18, 19, 20])]
        stats[str(h)] = {
            "n": len(p),
            "all_neg": int(((p < 0).sum(axis=1) == 7).sum()),
            "all_pos": int(((p > 0).sum(axis=1) == 7).sum()),
            "decay": int(((p[[14, 15, 16]].mean(axis=1) > 0) & (p[[19, 20]].mean(axis=1) < 0)).sum()),
            "revive": int(((p[[14, 15, 16]].mean(axis=1) < 0) & (p[[19, 20]].mean(axis=1) > 0)).sum()),
            "ushape": int(((p[[14, 15]].mean(axis=1) > 0) & (p[[16, 17, 18]].mean(axis=1) < 0) &
                           (p[[19, 20]].mean(axis=1) > 0)).sum()),
            "invu": int(((p[[14, 15]].mean(axis=1) < 0) & (p[[16, 17, 18]].mean(axis=1) > 0) &
                         (p[[19, 20]].mean(axis=1) < 0)).sum()),
            "cycle_rank_corr": round(float(np.mean(corrs)), 3),
            "cycle_rank_corr_each": [round(x, 3) for x in corrs],
        }
    cand["cycle_structure"] = stats
    L.append("### 表 L 轮次结构统计（主板，151 个组合 × 7 个完整轮次 #14–#20）\n")
    L.append("| 持有期 | 组合数 | 7轮全负 | 7轮全正 | 衰减(前三正→近两负) | 复苏(前三负→近两正) | U型 | 倒U型 | 相邻轮秩相关均值 |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for h in ("5", "20"):
        s = stats[h]
        L.append(f"| H={h} | {s['n']} | {s['all_neg']} | {s['all_pos']} | {s['decay']} | "
                 f"{s['revive']} | {s['ushape']} | {s['invu']} | {s['cycle_rank_corr']} |")
    L.append("")

    # 轮次样本外持续：前五轮(#14-#18, n_days 加权) → 后两轮(#19-#20)
    persist = {}
    for h in (5, 20):
        s = cyc[(cyc.board == 0) & (cyc.horizon == h)]
        dfp = []
        for (code, cn, fam), g in s.groupby(["code", "cn", "family"]):
            tr = g[g.cycle.isin([14, 15, 16, 17, 18])]
            te = g[g.cycle.isin([19, 20])]
            if tr.empty or te.empty:
                continue
            dfp.append((np.average(tr.mean_exc, weights=tr.n_days),
                        np.average(te.mean_exc, weights=te.n_days)))
        dfp = pd.DataFrame(dfp, columns=["train", "test"])
        pos_tr = dfp[dfp.train > 0]
        neg_tr = dfp[dfp.train < 0]
        persist[str(h)] = {
            "n": len(dfp),
            "rank_corr": round(float(dfp.train.rank().corr(dfp.test.rank())), 3),
            "pos_train_keep_pos": f"{int((pos_tr.test > 0).sum())}/{len(pos_tr)}",
            "neg_train_keep_neg": f"{int((neg_tr.test < 0).sum())}/{len(neg_tr)}",
            "pos_keep_rate": round(float((pos_tr.test > 0).mean()), 3) if len(pos_tr) else None,
            "neg_keep_rate": round(float((neg_tr.test < 0).mean()), 3) if len(neg_tr) else None,
        }
    cand["cycle_persistence"] = persist
    L.append("### 表 M 轮次样本外持续（主板，训练 #14–#18 → 检验 #19–#20，事件日加权）\n")
    L.append("| H | 组合数 | 秩相关 | 训练正→检验仍正 | 训练负→检验仍负 |")
    L.append("|---|---:|---:|---:|---:|")
    for h in ("5", "20"):
        p = persist[h]
        L.append(f"| H={h} | {p['n']} | {p['rank_corr']} | {p['pos_train_keep_pos']} ({p['pos_keep_rate']:.1%}) | "
                 f"{p['neg_train_keep_neg']} ({p['neg_keep_rate']:.1%}) |")
    L.append("")

    # 配对稳健性：最新轮 #20 单轮正/负与全样本一致性
    cand["meta"] = {
        "as_of": meta["as_of"], "start": meta["start"], "T": meta["T"], "S": meta["S"],
        "board_counts": meta["board_counts"], "pool_sizes": meta["pool_sizes"],
        "placebo_20d": meta["placebo_20d"], "cycles": meta["cycles"],
        "n_patterns": meta["n_patterns"], "n_rows": meta["n_rows"],
    }
    (SCRATCH / "report_tables.md").write_text("\n".join(L), encoding="utf-8")
    (SCRATCH / "candidates.json").write_text(json.dumps(cand, ensure_ascii=False, indent=1,
                                                        default=float), encoding="utf-8")
    print("候选计数：正向稳健", len(c_pos), "当前状态", len(cur_state),
          "状态轮动", len(rot), "反向稳健", len(c_neg), "小样本", len(small),
          "小历史板块", len(young), "当前小格", len(cur))
    print("轮次结构：", json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
