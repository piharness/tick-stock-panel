"""QMT/xtquant 连接诊断：定位「客户端在跑但连不上」的具体环节。

用法：python analysis/_diag_qmt_conn.py
"""
from __future__ import annotations

import glob
import os
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(args: list[str]) -> str:
    try:
        r = subprocess.run(args, capture_output=True, timeout=60)
        return r.stdout.decode("gbk", "ignore")
    except Exception as e:  # noqa: BLE001
        return f"<err {e}>"


print("=" * 62)
print("1) 可疑进程")
out = run(["tasklist", "/FO", "CSV", "/NH"])
hits = []
for line in out.splitlines():
    parts = line.split('","')
    if not parts:
        continue
    name = parts[0].strip('"').lower()
    if any(k in name for k in ("xt", "qmt", "itrader", "trader", "hx")):
        hits.append(line)
print("\n".join(hits[:15]) if hits else "  <无匹配>")

print("\n2) 58xxx 端口直连")
for port in range(58605, 58625):
    s = socket.socket()
    s.settimeout(0.35)
    try:
        s.connect(("127.0.0.1", port))
        print(f"  {port}  可连")
    except Exception:  # noqa: BLE001
        pass
    finally:
        s.close()
print("  （无输出即全部不可连）")

print("\n3) 安装目录线索")
seen = set()
for base in ("C:\\", "D:\\", "E:\\", os.path.expanduser("~")):
    for pat in ("*QMT*", "*qmt*", "*迅投*", "*极简*", "*gjzq*", "*hxzq*", "*国金*", "*华鑫*"):
        for c in glob.glob(os.path.join(base, pat)):
            if c in seen:
                continue
            seen.add(c)
            mark = [s for s in ("userdata_mini", "xtquant", "bin.x64", "XtMiniQmt.exe", "XtItrader.exe")
                    if os.path.exists(os.path.join(c, s))]
            print(f"  {c}  {' | '.join(mark)}")
if not seen:
    print("  <未找到常见目录，可用 Everything 搜 XtMiniQmt.exe>")

print("\n4) xtquant 调用")
sys.path.insert(0, str(ROOT / "data" / "_probe_t0" / "_extlib"))
try:
    from xtquant import xtdata  # noqa: PLC0415
    t = xtdata.get_full_tick(["510300.SH"])
    print("  ok:", t)
except Exception as e:  # noqa: BLE001
    print(f"  失败: {e}")
print("=" * 62)
