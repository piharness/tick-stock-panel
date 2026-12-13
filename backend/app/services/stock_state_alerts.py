"""个股五态的三条告警 —— 把「判断被打破」从被动查看变成主动推送。

## 三条规则（阈值与事件流/谱同源，见 _validate_stock_state_signals.py 的校准）

- **A1 事件流被打破**：最新判定「成立」的底部确认事件之后，又出现单日转入
  下行 ≥300 只。规则的 10 日持续性窗口只在事件时点算一次，第 11 日往后的
  崩塌不会改 verdict——这条告警补的就是这个盲区。
- **A2 谱骤降**：底部形成占比单日下降 ≥10pp。11/13–20 那种崩塌一天掉 20pp+，
  出清节奏被打断时页面不会自己喊。
- **A3 信号接近**：5 条跟踪信号任一进入「接近」（距触发 ≤5%）。hit 不算——
  信号已经触发是页面上的事实，不是需要推送的意外。

## 自愈语义（与龙虎榜 pull_miss 同款）

条件解除时 `delete_matching` 收回旧告警；再次触发时 `notify=False`（同一缺口
已推过就不再打扰）。评估失败只留 warning，绝不反噬 reconciler 主循环。
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

import polars as pl

from app.services import alert_store, stock_state

logger = logging.getLogger(__name__)

#: A1：成立事件被打破的单日转入下行阈值（与事件流规则同源）。
EVENT_BREAK_DN = 300
#: A2：底部形成占比的单日骤降阈值。
LADDER_DROP_PP = 0.10
SOURCE = "stock_state"


def _last_two_shares(data_dir: Path) -> list[float]:
    p = Path(data_dir) / "stock_state_history.parquet"
    try:
        df = pl.read_parquet(p, columns=["date", "n", "bottom_forming"])
    except (OSError, pl.exceptions.PolarsError):
        return []
    if df.height < 2:
        return []
    df = df.sort("date")
    return [(float(r["bottom_forming"]) / float(r["n"])) if r["n"] else 0.0 for r in df.tail(2).iter_rows(named=True)]


def evaluate(data_dir: Path) -> dict:
    """评估三条告警。返回 {a1, a2, a3} 的当前状态（触发/解除/数据缺失）。"""
    now_ms = int(time.time() * 1000)
    snap = stock_state.snapshot(data_dir)
    fired: list[dict] = []
    cleared = 0

    # ── A1 事件流被打破 ──
    a1 = {"state": "unknown"}
    try:
        ev = (snap or {}).get("event")
        series = (snap or {}).get("event_series") or []
        if ev and ev.get("verdict") == "成立":
            after = [x for x in series if x["date"] > ev["date"]]
            break_row = next((x for x in after if x["to_downtrend"] >= EVENT_BREAK_DN), None)
            if break_row:
                a1 = {"state": "fired", "at": break_row["date"], "dn": break_row["to_downtrend"]}
                fired.append({
                    "source": SOURCE, "type": "event_break", "severity": "warning",
                    "notify": True, "ts": now_ms,
                    "message": (
                        f"底部确认信号被打破：{ev['date']} 成立（峰值 {ev['peak']} 只）之后，"
                        f"{break_row['date']} 单日转入下行 {break_row['to_downtrend']} 只 ≥300。"
                        "出清节奏逆转，谱与事件流回到观察状态。"
                    ),
                })
            else:
                a1 = {"state": "clear"}
        else:
            a1 = {"state": "none"}      # 没有成立中的事件，谈不上打破
    except Exception as e:  # noqa: BLE001
        logger.warning("stock_state A1 评估失败: %s", e)
    if a1.get("state") != "fired":
        cleared += alert_store.delete_matching(data_dir, source=SOURCE, type="event_break")

    # ── A2 谱骤降 ──
    a2 = {"state": "unknown"}
    try:
        shares = _last_two_shares(data_dir)
        if len(shares) == 2:
            drop = shares[0] - shares[1]
            if drop >= LADDER_DROP_PP:
                a2 = {"state": "fired", "drop": round(drop, 3)}
                fired.append({
                    "source": SOURCE, "type": "ladder_drop", "severity": "warning",
                    "notify": True, "ts": now_ms,
                    "message": (
                        f"底部形成占比单日下降 {drop:.0%}（{shares[0]:.0%} → {shares[1]:.0%}），"
                        "出清节奏被打断——对应 11/13-20 那种「谱崩塌」，网格与倒T应收杠杆。"
                    ),
                })
            else:
                a2 = {"state": "clear", "drop": round(drop, 3)}
    except Exception as e:  # noqa: BLE001
        logger.warning("stock_state A2 评估失败: %s", e)
    if a2.get("state") != "fired":
        cleared += alert_store.delete_matching(data_dir, source=SOURCE, type="ladder_drop")

    # ── A3 信号接近 ──
    a3 = {"state": "unknown"}
    try:
        from app.services import lifecycle_signals

        sig = lifecycle_signals.build(data_dir)
        near = [x for x in sig.get("items", []) if x.get("state") == "near"]
        if near:
            a3 = {"state": "fired", "near": [x["id"] for x in near]}
            fired.append({
                "source": SOURCE, "type": "signal_near", "severity": "info",
                "notify": True, "ts": now_ms,
                "message": "跟踪信号接近触发：" + "；".join(
                    f"{x['label']}（{x['rule']}，现值 {x['value']}，触发线 {x['target']}）" for x in near
                ),
            })
        else:
            a3 = {"state": "clear"}
    except Exception as e:  # noqa: BLE001
        logger.warning("stock_state A3 评估失败: %s", e)
    if a3.get("state") != "fired":
        cleared += alert_store.delete_matching(data_dir, source=SOURCE, type="signal_near")

    if fired:
        # 同一告警已挂账则不再推送（_maybe_dispatch 只认 notify=True 的新条目）
        for ev in fired:
            ev["notify"] = alert_store.delete_matching(data_dir, source=ev["source"], type=ev["type"]) == 0
        alert_store.append_many(data_dir, fired)
    if cleared:
        logger.info("stock_state 告警收回 %d 条", cleared)

    return {"fired": [x["type"] for x in fired], "cleared": cleared, "a1": a1, "a2": a2, "a3": a3}
