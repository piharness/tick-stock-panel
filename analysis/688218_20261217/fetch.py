"""Fetch public Eastmoney data for 688218 (Jiangsu Beiren) and its industry board.

Writes raw JSON snapshots into this directory for audit/replay.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"}
SECID = "1.688218"


def get(url: str, params: dict | None = None, retries: int = 3) -> dict:
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read().decode("utf-8")
            return json.loads(raw)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1 + i)
    raise RuntimeError(f"{url}: {last}")


def save(name: str, obj) -> None:
    (HERE / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"saved {name} ({len(json.dumps(obj, ensure_ascii=False))} chars)")


def main() -> None:
    # 1) related boards for the stock; the industry board is 自动化设备 (BK1237 on 2026-12-17)
    rel = get(
        "https://push2.eastmoney.com/api/qt/slist/get",
        {
            "spt": 3, "fltt": 2, "invt": 2, "fields": "f12,f13,f14,f3,f2",
            "secid": SECID, "pn": 1, "np": 1, "pz": 20,
        },
    )
    save("related_boards.json", rel)
    board = [x for x in rel["data"]["diff"] if x["f14"] == "自动化设备"]
    if not board:
        print("no exact 自动化设备 board in related boards", file=sys.stderr)
        sys.exit(2)
    bk = board[0]["f12"]
    print("board code:", bk, "board change pct:", board[0]["f3"])

    # 2) board constituents, all, sorted by change pct ascending
    cons = get(
        "https://push2.eastmoney.com/api/qt/clist/get",
        {
            "pn": 1, "pz": 300, "po": 0, "np": 1, "fltt": 2, "invt": 2,
            "fid": "f3", "fs": f"b:{bk}",
            "fields": "f2,f3,f4,f5,f6,f8,f12,f14,f20,f21,f62,f184",
        },
    )
    save("board_constituents.json", cons)
    print("constituents:", cons["data"]["total"], "returned:", len(cons["data"]["diff"]))

    # 3) stock snapshot
    snap = get(
        "https://push2.eastmoney.com/api/qt/stock/get",
        {
            "secid": SECID,
            "fields": "f43,f44,f45,f46,f47,f48,f50,f51,f52,f57,f58,f60,f116,f117,f127,f128,f162,f164,f166,f167,f168,f169,f170",
        },
    )
    save("stock_snapshot.json", snap)

    # 4) daily money flow history
    try:
        df = get(
            "https://push2.eastmoney.com/api/qt/stock/fflow/daykline/get",
            {
                "secid": SECID, "lmt": 30, "klt": 101,
                "fields1": "f1,f2,f3,f7",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
            },
        )
        save("fflow_daily.json", df)
    except Exception as e:  # noqa: BLE001
        print("fflow_daily failed:", e)

    # 5) today's intraday money flow (1-minute)
    try:
        ff = get(
            "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get",
            {
                "secid": SECID, "lmt": 0, "klt": 1,
                "fields1": "f1,f2,f3,f7",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
            },
        )
        save("fflow_intraday.json", ff)
    except Exception as e:  # noqa: BLE001
        print("fflow_intraday failed:", e)

    # 6) board daily kline (for relative strength / industry context)
    try:
        kl = get(
            "https://push2his.eastmoney.com/api/qt/stock/kline/get",
            {
                "secid": f"90.{bk}", "klt": 101, "fqt": 1, "lmt": 120, "end": "20500101",
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
            },
        )
        save("board_kline.json", kl)
    except Exception as e:  # noqa: BLE001
        print("board_kline failed:", e)

    # 7) announcements
    try:
        ann = get(
            "https://np-anotice-stock.eastmoney.com/api/security/ann",
            {
                "sr": -1, "page_size": 20, "page_index": 1, "ann_type": "A",
                "client_source": "web", "stock_list": "688218", "f_node": 0, "s_node": 0,
            },
        )
        save("announcements.json", ann)
    except Exception as e:  # noqa: BLE001
        print("announcements failed:", e)

    # 8) dragon-tiger list history for this stock
    try:
        lhb = get(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            {
                "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
                "columns": "ALL",
                "filter": '(SECURITY_CODE="688218")',
                "pageNumber": 1, "pageSize": 30,
                "sortColumns": "TRADE_DATE", "sortTypes": -1,
                "source": "WEB", "client": "WEB",
            },
        )
        save("lhb.json", lhb)
    except Exception as e:  # noqa: BLE001
        print("lhb failed:", e)


if __name__ == "__main__":
    main()
