#!/usr/bin/env python
"""进程外每日数据体检探针 —— 唯一能发现「容器没起来 / 今天该跑的都没跑」的机制。

## 它回答什么

web 进程里的 APScheduler 是唯一的定时注册点 (`daily_pipeline.start_scheduler`),
容器在跑就都有、容器不在就都没有, 且没有任何外部心跳回答「今天该跑的都跑了吗」
(见 docs/data-maintenance.md G7)。本探针独立于 web 进程运行:

  * 每天 21:30 (Asia/Shanghai = UTC+8) 跑一次 `data_maintenance_audit.py --strict --alert`;
  * 读违约清单, 有红/容量越界/未登记/有洞就推飞书 + 企业微信;
  * 干净也发一条「体检通过」—— 静默无法区分「健康」与「探针自己死了」;
  * 审计脚本只用 stdlib + analysis/trading_calendar, 本探针也只依赖 stdlib,
    因此不 import 后端、不需要项目依赖, 容器(甚至镜像)挂了它照样能报。

## 与 backend 的唯二协议对齐点

飞书 text 消息(含 HMAC-SHA256 签名)与企业微信 text 消息的载荷格式, 与
`backend/app/services/webhook_adapter.py` 保持一致。这两处是「同一真相的两个
定义点」, 但探针必须独立于 app 进程才能在其宕机时报警, 故此处用 ~40 行 stdlib
实现对齐, 而不是 import webhook_adapter(它懒加载 httpx, 会把探针拖回项目依赖)。
改动对齐点(如飞书签名算法变更)时必须同步两处。

## 为什么用 UTC 算术而不是 tzdata

`python:3.12-slim` 默认不含 tzdata, 而 `datetime.now(timezone.utc)` 与固定
`UTC+8`(中国无夏令时) 纯 stdlib 即可表达「每天 21:30 北京时间」, 免装包、免时区坑。

用法:
  python scripts/ops/maintenance_probe.py --once            # 立刻跑一次(诊断/验证)
  python scripts/ops/maintenance_probe.py                   # 常驻循环, 每天 21:30
  python scripts/ops/maintenance_probe.py --at 21:30        # 自定义时点
  python scripts/ops/maintenance_probe.py --quiet-when-clean  # 干净时不发心跳
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST_OFFSET = timedelta(hours=8)
WECOM_HOOK_PREFIX = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
_MAX_LEN = 500  # 与 webhook_adapter 一致, 避免刷屏/超限


def root_dir() -> Path:
    """仓库/镜像根: 本文件在 scripts/ops/ 下, 上溯两级即根 (/app 或仓库根)。"""
    env = os.environ.get("TICKFLOW_ROOT")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2]


# ---- 飞书 / 企业微信 (stdlib, 与 webhook_adapter 协议对齐) ----

def _post_json(url: str, payload: dict) -> int:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status


def _feishu_sign(timestamp: str, secret: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def send_feishu(url: str, title: str, body: str, secret: str = "") -> bool:
    if not url or not url.startswith("https://open.feishu.cn/open-apis/bot/v2/hook/"):
        return False
    text = f"{title}\n{body}".strip()[:_MAX_LEN]
    if not text:
        return False
    payload: dict = {"msg_type": "text", "content": {"text": text}}
    if secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = _feishu_sign(ts, secret)
    try:
        code = _post_json(url, payload)
        return 200 <= code < 300
    except Exception as e:  # noqa: BLE001 — 推送失败只打印, 不阻断探针
        print(f"[probe] 飞书推送失败: {e}", file=sys.stderr)
        return False


def _normalize_wecom_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith(WECOM_HOOK_PREFIX):
        return url
    if " " in url or "/" in url or "?" in url:
        return ""
    if len(url) >= 20:
        return f"{WECOM_HOOK_PREFIX}?key={url}"
    return ""


def send_wecom(url: str, title: str, body: str) -> bool:
    url = _normalize_wecom_url(url)
    if not url:
        return False
    text = f"{title}\n{body}".strip()[:_MAX_LEN]
    if not text:
        return False
    try:
        code = _post_json(url, {"msgtype": "text", "text": {"content": text}})
        return 200 <= code < 300
    except Exception as e:  # noqa: BLE001
        print(f"[probe] 企业微信推送失败: {e}", file=sys.stderr)
        return False


# ---- 偏好读取 (与 preferences.json 同源, 只读) ----

def load_webhooks(data_dir: Path) -> dict:
    """从 data/user_data/preferences.json 读 webhook 配置 (仅飞书 + 企业微信)。"""
    p = data_dir / "user_data" / "preferences.json"
    out = {"feishu_url": "", "feishu_secret": "", "wecom_url": ""}
    if not p.is_file():
        return out
    try:
        prefs = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    out["feishu_url"] = prefs.get("feishu_webhook_url", "") or ""
    out["feishu_secret"] = prefs.get("feishu_webhook_secret", "") or ""
    out["wecom_url"] = prefs.get("wecom_webhook_url", "") or ""
    return out


# ---- 审计执行 ----

def run_audit(root: Path, alert_path: Path) -> tuple[int, str]:
    """跑 data_maintenance_audit.py --strict --alert, 返回 (退出码, stderr)。"""
    audit = root / "scripts" / "data_maintenance_audit.py"
    try:
        proc = subprocess.run(
            [sys.executable, str(audit), "--strict", "--alert", str(alert_path)],
            capture_output=True,
            text=True,
            timeout=1800,
        )
        return proc.returncode, (proc.stderr or "").strip()
    except Exception as e:  # noqa: BLE001
        return -1, f"{type(e).__name__}: {e}"


def build_message(alert: dict) -> str:
    """把审计告警 JSON 收敛成一条人读摘要; 干净时给「体检通过」。"""
    b = alert.get("breaches", {}) or {}
    parts: list[str] = []

    def _fmt(name: str, items: list[str]) -> str:
        items = list(items or [])
        if not items:
            return ""
        shown = "、".join(items[:8]) + ("…" if len(items) > 8 else "")
        return f"{name} {len(items)}：{shown}"

    for name, key in (("红", "red"), ("容量越界", "cap"), ("未登记", "unregistered"), ("有洞", "holed")):
        line = _fmt(name, b.get(key))
        if line:
            parts.append(line)

    body = f"as_of={alert.get('as_of')}  上一交易日={alert.get('prev_session')}"
    if parts:
        body += "\n" + "  ".join(parts)
    else:
        body += "  — 体检通过"
    tally = alert.get("tally")
    if tally:
        body += "\n汇总 " + json.dumps(tally, ensure_ascii=False)
    return body


def next_run(now_utc: datetime, hhmm: str) -> datetime:
    """下一次「北京时间 hhmm」对应的 UTC 时刻 (纯 UTC 算术, 无夏令时)。"""
    hh, mm = (int(x) for x in hhmm.split(":", 1))
    target = datetime(now_utc.year, now_utc.month, now_utc.day, hh, mm,
                      tzinfo=timezone.utc) - CST_OFFSET
    if target <= now_utc:
        target += timedelta(days=1)
    return target


def run_once(root: Path, alert_path: Path, quiet_when_clean: bool) -> int:
    """执行一轮: 跑审计 → 读清单 → 推送。返回是否成功(0=成功, 1=审计违约或异常)。"""
    wb = load_webhooks(root / "data")
    rc, err = run_audit(root, alert_path)

    if rc not in (0, 1) or not alert_path.is_file():
        # 审计自身异常(非 0/1)或没写出清单: 这本身就是要报警的事
        msg = f"审计脚本异常退出 rc={rc}" + (f"\n{err[:400]}" if err else "")
        print(f"[probe] {msg}", file=sys.stderr)
        _push(wb, "TickFlow 数据体检异常", msg)
        return 1

    try:
        alert = json.loads(alert_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        _push(wb, "TickFlow 数据体检异常", f"读告警清单失败: {e}")
        return 1

    b = alert.get("breaches", {}) or {}
    has_issue = bool(b.get("red") or b.get("cap") or b.get("unregistered") or b.get("holed"))
    if has_issue:
        _push(wb, "TickFlow 数据体检告警", build_message(alert))
        return 1
    if not quiet_when_clean:
        _push(wb, "TickFlow 数据体检", build_message(alert))
    return 0


def _push(wb: dict, title: str, body: str) -> None:
    print(f"[probe] {title}\n{body}")
    sent = False
    if wb.get("feishu_url"):
        sent = send_feishu(wb["feishu_url"], title, body, wb.get("feishu_secret", "")) or sent
    if wb.get("wecom_url"):
        sent = send_wecom(wb["wecom_url"], title, body) or sent
    if not sent:
        print("[probe] 未配置 webhook 或推送失败, 仅记录到 stdout (docker logs)", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(description="进程外每日数据体检探针")
    ap.add_argument("--once", action="store_true", help="只跑一轮就退出 (诊断/验证用)")
    ap.add_argument("--at", default="21:30", help="每日触发时点 HH:MM (北京时间, 默认 21:30)")
    ap.add_argument("--quiet-when-clean", action="store_true",
                    help="体检通过时不发心跳 (不推荐: 静默无法区分健康与探针死亡)")
    args = ap.parse_args()

    root = root_dir()
    # 告警清单写到 /tmp 而不是 data/ —— ops 容器把 ./data 挂成只读, 审计只读盘、
    # 清单是探针自己的中间产物, 必须落在可写处(容器内 /tmp, 宿主临时目录均可)。
    env_path = os.environ.get("PROBE_ALERT_PATH", "").strip()
    alert_path = Path(env_path) if env_path else (
        Path(tempfile.gettempdir()) / "dma-probe-alert.json")

    if args.once:
        return run_once(root, alert_path, args.quiet_when_clean)

    # 常驻循环: 算下一次触发点, 睡到它, 跑一轮, 再算下一次。跑一轮本身若崩溃,
    # 外层 try 兜住并推异常, 不让循环死掉(容器 restart=unless-stopped 是最后防线)。
    while True:
        target = next_run(datetime.now(timezone.utc), args.at)
        sleep_s = max(0.0, (target - datetime.now(timezone.utc)).total_seconds())
        print(f"[probe] 下次体检 {target.isoformat()} (北京时间 {args.at}), 等待 {sleep_s:.0f}s")
        time.sleep(sleep_s)
        try:
            run_once(root, alert_path, args.quiet_when_clean)
        except Exception as e:  # noqa: BLE001 — 一轮崩了不能把探针带死
            print(f"[probe] 一轮体检异常: {e}", file=sys.stderr)
            try:
                wb = load_webhooks(root / "data")
                _push(wb, "TickFlow 数据体检异常", f"{type(e).__name__}: {e}")
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    raise SystemExit(main())
