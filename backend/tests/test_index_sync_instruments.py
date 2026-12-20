"""指数/ETF 维表同步：单交易所失败不许把整表缩水。

2026-12-18 真实事故：09:10 拉 SH ETF 返回 503，旧实现只记一条 WARNING，
继续把「仅 SZ」的 811 行写回 instruments_etf ⇒ 沪市 510300/510050 全部消失；
随后 etf_lifecycle 只算出 329 只（仅深市），页面上的五态分布少了整个沪市。

契约与个股维表（test_instrument_sync_coverage.py）一致：
1. 失败交易所用旧表该交易所的行补齐，总数不许变小；
2. 失败且旧表也没有该交易所的行 → 抛错，不用残缺结果覆盖；
3. 只对沪深强制；北交所当前没有 ETF，瞬时失败不升级成整表失败；
4. 全部为空 → 返回 0，旧表原样保留。
"""
from __future__ import annotations

from types import SimpleNamespace

import polars as pl
import pytest

from app.services import index_sync


class _FakeExchanges:
    def __init__(self, items: dict[str, list[dict] | Exception]):
        self.items = items
        self.calls: list[tuple[str, str]] = []

    def get_instruments(self, ex: str, instrument_type: str = "etf"):
        self.calls.append((ex, instrument_type))
        value = self.items.get(ex, [])
        if isinstance(value, Exception):
            raise value
        return value


class _FakeClient:
    def __init__(self, exchanges: _FakeExchanges) -> None:
        self.exchanges = exchanges


class _FakeRepo:
    def __init__(self, tmp_path, etf: list[dict] | None = None, index: list[dict] | None = None):
        self.store = SimpleNamespace(data_dir=tmp_path)
        self.etf = pl.DataFrame(etf or [])
        self.index = pl.DataFrame(index or [])
        self.saved_etf: pl.DataFrame | None = None
        self.saved_index: pl.DataFrame | None = None
        self.refreshed: list[tuple[str, ...] | None] = []

    def get_etf_instruments(self):
        return self.etf

    def get_index_instruments(self):
        return self.index

    def save_etf_instruments(self, df: pl.DataFrame) -> None:
        self.saved_etf = df

    def save_index_instruments(self, df: pl.DataFrame) -> None:
        self.saved_index = df

    def refresh_index_views(self, only=None) -> None:
        self.refreshed.append(tuple(only) if only is not None else None)


def _row(symbol: str, name: str) -> dict:
    return {
        "symbol": symbol, "name": name,
        "code": symbol.split(".")[0], "asset_type": "etf",
    }


def _old_etf() -> list[dict]:
    return [
        _row("510300.SH", "沪深300ETF华泰柏瑞(旧)"),
        _row("159915.SZ", "创业板ETF易方达(旧)"),
    ]


def test_etf_sh_failure_backfills_from_existing_table(tmp_path, monkeypatch):
    repo = _FakeRepo(tmp_path, etf=_old_etf())
    fake = _FakeExchanges({
        "SH": ConnectionError("<html><body><h1>503 Service Unavailable</h1></body></html>"),
        "SZ": [_row("159915.SZ", "创业板ETF易方达"), _row("159919.SZ", "沪深300ETF嘉实")],
        "BJ": [],
    })
    monkeypatch.setattr(index_sync, "get_client", lambda: _FakeClient(fake))

    rows = index_sync.sync_etf_instruments(repo)

    assert rows == 3
    assert repo.saved_etf is not None
    saved = repo.saved_etf
    assert saved.height == 3
    assert saved.filter(pl.col("symbol") == "510300.SH")["name"].to_list() == ["沪深300ETF华泰柏瑞(旧)"]
    # 成功交易所的新结果优先
    assert saved.filter(pl.col("symbol") == "159915.SZ")["name"].to_list() == ["创业板ETF易方达"]
    assert saved.filter(pl.col("symbol") == "159919.SZ").height == 1


def test_etf_sh_failure_without_history_refuses_to_overwrite(tmp_path, monkeypatch):
    repo = _FakeRepo(tmp_path, etf=[_row("159915.SZ", "创业板ETF易方达(旧)")])
    fake = _FakeExchanges({
        "SH": ConnectionError("503 Service Unavailable"),
        "SZ": [_row("159915.SZ", "创业板ETF易方达")],
        "BJ": [],
    })
    monkeypatch.setattr(index_sync, "get_client", lambda: _FakeClient(fake))

    with pytest.raises(RuntimeError, match="SH"):
        index_sync.sync_etf_instruments(repo)

    assert repo.saved_etf is None


def test_index_sh_failure_backfills_from_existing_table(tmp_path, monkeypatch):
    repo = _FakeRepo(tmp_path, index=[
        _row("000001.SH", "上证指数(旧)"), _row("399001.SZ", "深证成指(旧)"),
    ])
    fake = _FakeExchanges({
        "SH": ConnectionError("503 Service Unavailable"),
        "SZ": [_row("399001.SZ", "深证成指"), _row("399006.SZ", "创业板指")],
        "BJ": [],
    })
    monkeypatch.setattr(index_sync, "get_client", lambda: _FakeClient(fake))
    # 免费档：不做 CN_Index 付费补充
    monkeypatch.setattr("app.tickflow.policy.detect_capabilities", lambda force=False: None)

    rows = index_sync.sync_index_instruments(repo, pull_index=True, pull_etf=False)

    assert rows == 3
    assert repo.saved_index is not None
    assert repo.saved_index.filter(pl.col("symbol") == "000001.SH").height == 1
    assert repo.saved_index.filter(pl.col("symbol") == "399006.SZ").height == 1
    assert repo.saved_etf is None


def test_bj_failure_is_not_fatal_for_etf(tmp_path, monkeypatch):
    """北交所当前没有 ETF；BJ 503 不应把整表同步判死。"""
    repo = _FakeRepo(tmp_path, etf=_old_etf())
    fake = _FakeExchanges({
        "SH": [_row("510300.SH", "沪深300ETF华泰柏瑞")],
        "SZ": [_row("159915.SZ", "创业板ETF易方达")],
        "BJ": ConnectionError("503 Service Unavailable"),
    })
    monkeypatch.setattr(index_sync, "get_client", lambda: _FakeClient(fake))

    rows = index_sync.sync_etf_instruments(repo)

    assert rows == 2
    assert repo.saved_etf is not None
    assert repo.saved_etf.height == 2


def test_all_empty_keeps_existing_table(tmp_path, monkeypatch):
    repo = _FakeRepo(tmp_path, etf=_old_etf())
    fake = _FakeExchanges({"SH": [], "SZ": [], "BJ": []})
    monkeypatch.setattr(index_sync, "get_client", lambda: _FakeClient(fake))

    assert index_sync.sync_etf_instruments(repo) == 0
    assert repo.saved_etf is None
