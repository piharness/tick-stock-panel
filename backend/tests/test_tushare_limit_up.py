"""Tushare 历史涨停原因：字段映射、协议错误分类、幂等落盘。

这些断言的价值在于**不许猜**：
- 时间格式四种写法都要认，认不出宁可 None（猜 00:00 会污染「首封中位」）；
- 权限不足必须与网络失败分开（前者重跑一万次也没用）；
- 已有文件不覆盖（同花顺直连是一手数据，不能被子集覆盖）。
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest

from app.services import limit_up_pool as pool
from app.services import tushare_client as tc


# ── 字段映射 ────────────────────────────────────────────────────────────
def test_parse_clock_accepts_four_notations():
    assert pool._parse_clock("092500") == "09:25"
    assert pool._parse_clock("92500") == "09:25"
    assert pool._parse_clock("09:25:00") == "09:25"
    assert pool._parse_clock("14:57") == "14:57"


def test_parse_clock_rejects_garbage_instead_of_guessing():
    """认不出就 None。猜 00:00 会让「首封中位」被午夜污染。"""
    assert pool._parse_clock(None) is None
    assert pool._parse_clock("") is None
    assert pool._parse_clock("0") is None
    assert pool._parse_clock("abc") is None
    assert pool._parse_clock("25:00") is None
    assert pool._parse_clock("09:99") is None


def test_normalize_tushare_row_maps_every_field():
    raw = {
        "ts_code": "000158.SZ",
        "trade_date": "20241125",
        "name": "常山北明",
        "lu_desc": "华为昇腾+算力+词元工厂",
        "open_num": 1,
        "tag": "6天6板",
        "status": "T字板",
        "first_lu_time": "92500",
        "last_lu_time": "14:57:00",
        "limit_amount": 668181062.0,
        "turnover_rate": 18.17,
        "free_float": 35566791902.2,
        "pct_chg": 9.985,
        "limit_up_suc_rate": 0.83,
    }
    row = pool.normalize_tushare_row(raw)
    assert row is not None
    assert row["symbol"] == "000158.SZ"
    assert row["reason"] == "华为昇腾+算力+词元工厂"
    assert row["first_seal"] == "09:25"
    assert row["last_seal"] == "14:57"
    assert row["opens"] == 1
    assert row["high_days"] == "6天6板"
    assert row["boards"] == 6
    assert row["limit_type"] == "T字板"
    assert row["seal_amount"] == pytest.approx(668181062.0)
    assert row["turnover_rate"] == pytest.approx(18.17)   # 百分数原样，不再 /100
    assert row["change_pct"] == pytest.approx(0.09985)    # 百分数 → 小数
    assert row["source"] == "tushare"
    # 键集合必须与同花顺直连完全一致，否则 write_day 会漏列
    assert set(row) == set(pool.COLUMNS)


def test_normalize_tushare_row_falls_back_to_status_for_boards():
    """tag 缺失时用 status 的「N连板」，别把 6 连板写成首板。"""
    row = pool.normalize_tushare_row({
        "ts_code": "600000.SH", "name": "浦发银行", "lu_desc": "银行",
        "status": "3连板", "tag": None,
    })
    assert row is not None
    assert row["boards"] == 3
    assert row["limit_type"] == "3连板"


def test_normalize_rejects_bad_symbols():
    for bad in ("000158", "000158.HK", "ABCDEF.SZ", "", None, "000158..SZ"):
        assert pool._norm_tushare_symbol(bad) is None
    assert pool._norm_tushare_symbol("430047.BJ") == "430047.BJ"
    # 尾随空格是接口常见的脏数据，容忍（strip 后仍是合法代码）
    assert pool._norm_tushare_symbol("000158.SZ ") == "000158.SZ"
    assert pool._norm_tushare_symbol("000158.sz") == "000158.SZ"


# ── 协议与错误分类 ──────────────────────────────────────────────────────
class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def test_call_returns_fields_and_items(monkeypatch):
    monkeypatch.setattr(tc.httpx, "post", lambda *a, **k: _Resp({
        "code": 0,
        "data": {"fields": ["ts_code", "lu_desc"], "items": [["000158.SZ", "算力"]]},
    }))
    fields, items = tc.call("limit_list_ths", {}, token="x")
    assert fields == ["ts_code", "lu_desc"]
    assert items == [["000158.SZ", "算力"]]


def test_call_separates_permission_from_network(monkeypatch):
    """积分不足重跑一万次也没用 —— 必须与网络失败区分开。"""
    monkeypatch.setattr(tc.httpx, "post", lambda *a, **k: _Resp(
        {"code": 40001, "msg": "抱歉，您没有访问该接口的权限"}
    ))
    with pytest.raises(tc.TushareError) as ei:
        tc.call("limit_list_ths", {}, token="x")
    assert ei.value.no_permission is True
    assert ei.value.no_token is False

    import httpx as _httpx

    def _boom(*a, **k):
        raise _httpx.ConnectError("boom")

    monkeypatch.setattr(tc.httpx, "post", _boom)
    with pytest.raises(tc.TushareError) as ei2:
        tc.call("limit_list_ths", {}, token="x")
    assert ei2.value.no_permission is False


def test_rows_as_dicts_drops_misaligned_rows():
    """列数不齐时丢行而不是错位：静默错位比丢行更贵。"""
    out = tc.rows_as_dicts(["a", "b"], [["1", "2"], ["3"], ["4", "5"]])
    assert out == [{"a": "1", "b": "2"}, {"a": "4", "b": "5"}]


def test_resolve_token_env_wins(monkeypatch, tmp_path: Path):
    (tmp_path / "user_data").mkdir()
    (tmp_path / "user_data" / "secrets.json").write_text(
        '{"tushare_token": "file-token"}', encoding="utf-8"
    )
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    assert tc.resolve_token(tmp_path) == "file-token"
    monkeypatch.setenv("TUSHARE_TOKEN", "env-token")
    assert tc.resolve_token(tmp_path) == "env-token"


# ── 落盘 ────────────────────────────────────────────────────────────────
def _row(symbol: str = "000158.SZ", **kw) -> dict:
    base = {
        "symbol": symbol, "name": "常山北明", "reason": "算力", "first_seal": "09:25",
        "last_seal": "14:57", "opens": 0, "high_days": "6天6板", "boards": 6,
        "limit_type": "T字板", "seal_amount": 6.6e8, "turnover_rate": 18.1,
        "float_mcap": 3.5e10, "change_pct": 0.0998, "suc_rate": 0.8,
    }
    base.update(kw)
    return base


def test_write_day_fills_source_and_is_readable(tmp_path: Path):
    pool.write_day(tmp_path, date(2024, 11, 25), [_row()], source="tushare")
    loaded = pool.load_day(tmp_path, date(2024, 11, 25))
    assert loaded["000158.SZ"]["source"] == "tushare"
    assert loaded["000158.SZ"]["boards"] == 6

    # 行里自带 source 时不被参数覆盖
    pool.write_day(tmp_path, date(2024, 11, 26), [_row(source="ths")], source="tushare")
    assert pool.load_day(tmp_path, date(2024, 11, 26))["000158.SZ"]["source"] == "ths"


def test_write_day_empty_still_records(tmp_path: Path):
    """空表也要落盘：记住「这天拉过且没有涨停」，避免反复探测。"""
    pool.write_day(tmp_path, date(2024, 11, 30), [])
    assert pool.has_day(tmp_path, date(2024, 11, 30))
    assert pool.load_day(tmp_path, date(2024, 11, 30)) == {}


def test_audit_counts_legacy_and_new_sources(tmp_path: Path):
    """加 source 列之前落的盘不能被算成新源，也不能被漏掉。"""
    path = pool.day_path(tmp_path, date(2024, 11, 25))
    path.parent.mkdir(parents=True, exist_ok=True)
    legacy = {k: v for k, v in pool.COLUMNS.items() if k != "source"}
    pl.DataFrame([_row()], schema=legacy).write_parquet(path)

    pool.write_day(tmp_path, date(2024, 11, 26), [_row(source="tushare")])
    a = pool.audit(tmp_path)
    assert a["days"] == 2
    assert a["by_source"]["ths(legacy)"] == 1
    assert a["by_source"]["tushare"] == 1
    assert a["seal_median"] == pytest.approx(6.6e8)
