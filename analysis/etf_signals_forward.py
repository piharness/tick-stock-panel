"""ETF 信号前向账本的每日登记口（reconciler 调用）。

只做两件事：
1. 强制重建 ETF 信号快照 —— `build_snapshot` 会幂等登记当前信号并结算到期记录；
2. 写 `etf_signals_forward_state.json`，供 reconciler 的 `verify` 判断当日账本
   是否已经对齐预期交易日。

不把“登记”塞进页面请求：页面请求是用户触发的，可能发生在收盘后任意时刻，也可能
整天没人打开。这里只负责当天数据入库后的固定登记；**迟到补录仍会标 late**，但
本脚本在数据日当天运行，入场尚未发生（t+1 开盘），属于真正的前向记录。

用法：
    backend/.venv/Scripts/python.exe analysis/etf_signals_forward.py --record
    backend/.venv/Scripts/python.exe analysis/etf_signals_forward.py --status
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

from app.services import etf_signal_snapshot as es  # noqa: E402

BJT = timezone(timedelta(hours=8))
STATE_PATH = ROOT / "data" / "user_data" / "etf_signals_forward_state.json"


def record(data_dir: Path) -> dict:
    snap = es.refresh_snapshot(data_dir)
    ledger = snap.get("forward_ledger") or {}
    summary = ledger.get("summary") or {}
    state = {
        "as_of": snap.get("as_of"),
        "recorded_at": datetime.now(BJT).isoformat(timespec="seconds"),
        "summary": summary,
    }
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(STATE_PATH)
    return state


def main() -> None:
    ap = argparse.ArgumentParser(description="ETF 信号前向账本每日登记")
    ap.add_argument("--record", action="store_true", help="重建快照并登记（reconciler 用）")
    ap.add_argument("--status", action="store_true", help="只读状态文件")
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    args = ap.parse_args()
    if args.status:
        if STATE_PATH.exists():
            print(STATE_PATH.read_text(encoding="utf-8"))
        else:
            print("no state")
        return
    if not args.record:
        ap.error("需要 --record 或 --status")
    state = record(Path(args.data_dir))
    print(json.dumps(state, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
