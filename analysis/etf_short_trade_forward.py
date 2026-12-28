"""ETF 短交易前向账本的每日登记口（reconciler 调用）。

只做两件事：
1. 强制重建短交易快照 —— 快照会幂等登记当前池并结算已到终态的信号；
2. 写 ``etf_short_trade_forward_state.json``，供 reconciler 验证当日账本是否对齐。

页面请求可以触发快照，但页面可能整天没人打开；这里保证信号日当天收盘后
有固定登记。数据日当天登记才算正式记录；隔日补跑仍入账但标 late。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.services import etf_short_trade_forward as fwd
from app.services import etf_short_trade_snapshot as es

BJT = timezone(timedelta(hours=8))


def record(data_dir: Path) -> dict:
    snap = es.refresh_snapshot(data_dir)
    ledger = snap.get("forward_ledger") or {}
    summary = ledger.get("summary") or {}
    state = {
        "as_of": snap.get("as_of"),
        "recorded_at": datetime.now(BJT).isoformat(timespec="seconds"),
        "pool_n": len(snap.get("pool") or []),
        "summary": summary,
    }
    path = fwd.state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)
    return state


def main() -> None:
    ap = argparse.ArgumentParser(description="ETF 短交易前向账本每日登记")
    ap.add_argument("--record", action="store_true", help="重建快照并登记（reconciler 用）")
    ap.add_argument("--status", action="store_true", help="只读状态文件")
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    if args.status:
        path = fwd.state_path(data_dir)
        if path.exists():
            print(path.read_text(encoding="utf-8"))
        else:
            print("no state")
        return
    if not args.record:
        ap.error("需要 --record 或 --status")
    state = record(data_dir)
    print(json.dumps(state, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
