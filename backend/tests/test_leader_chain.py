"""主线龙头图谱 service / 回放 / API 契约测试。

覆盖：
* 分类法结构、分位与评分、角色互斥、热度排序；
* 成分构造：概念/行业对齐、完整代码过滤、seeds 绕过行业过滤、exclude；
* 合成 25 个交易日分区上的端到端计算（ret5/ret20、ST 剔除、缺失日期不回退）；
* 历史回放脚本的输出结构；
* 扩展路由参数解析。
"""
from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.custom.leader_chain.routes import build_router
from app.services import leader_chain as lc
from scripts import leader_chain_replay as replay


@pytest.fixture(autouse=True)
def _clean_caches():
    lc.invalidate_cache()
    lc._TAXONOMY_CACHE.clear()
    yield
    lc.invalidate_cache()
    lc._TAXONOMY_CACHE.clear()


def _weekdays(n: int, start: date = date(2026, 11, 2)) -> list[date]:
    out: list[date] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _concept_map() -> pl.DataFrame:
    rows = [
        ("000001.SZ", "概念A"),
        ("000002.SZ", "概念A"),
        ("000001", "概念A"),  # 裸代码：必须被完整代码过滤掉
        ("000002.SZ", "概念B"),
        ("000003.SZ", "概念B"),
        ("000005.SZ", "概念B"),
        ("000001.SZ", "融资融券"),
        ("000002.SZ", "融资融券"),
    ]
    return pl.DataFrame(rows, schema={"_sym_up": pl.Utf8, "concept": pl.Utf8}, orient="row")


def _industry_map() -> pl.DataFrame:
    rows = [
        ("000001.SZ", "半导体-半导体设备"),
        ("000002.SZ", "银行-银行"),
        ("000003.SZ", "半导体-半导体设备"),
        ("000004.SZ", "半导体-半导体设备"),
        ("000005.SZ", "银行-银行"),
    ]
    return pl.DataFrame(rows, schema={"_sym_up": pl.Utf8, "industry": pl.Utf8}, orient="row")


def _fake_maps(_repo, kind: str):
    if kind == "concept":
        df = _concept_map()
        return df, df["concept"].n_unique()
    df = _industry_map()
    return df, df["industry"].n_unique()


def _taxonomy() -> dict:
    return {
        "version": 1,
        "revision": "test",
        "membership_note": "测试快照",
        "categories": ["测试"],
        "lines": [
            {
                "id": "t_line",
                "name": "测试主线",
                "category": "测试",
                "thesis": "测试逻辑",
                "chains": [
                    {
                        "id": "t_chain",
                        "title": "测试链",
                        "nodes": [
                            {
                                "id": "t_concept",
                                "label": "概念节点",
                                "logic": "首节点",
                                "concepts": ["概念A"],
                                "industry_l1": ["半导体"],
                            },
                            {
                                "id": "t_industry",
                                "label": "行业节点",
                                "logic": "第二节点",
                                "industry_l2": ["半导体设备"],
                                "seeds": ["000005.SZ"],
                            },
                            {
                                "id": "t_excluded",
                                "label": "带排除节点",
                                "logic": "第三节点",
                                "industry_l2": ["半导体设备"],
                                "exclude": ["000005.SZ"],
                            },
                        ],
                    }
                ],
            }
        ],
    }


def _write_dataset(root, n_days: int = 25) -> list[date]:
    days = _weekdays(n_days)
    specs = {
        # symbol: (name, total_shares, daily_step, turnover, boards_last)
        "000001.SZ": ("强龙", 1.0e10, 0.004, 3.0, 2),
        "000002.SZ": ("被过滤", 5.0e9, 0.001, 1.0, 0),
        "000003.SZ": ("跟随", 1.0e9, 0.002, 6.0, 1),
        "000004.SZ": ("ST测试", 1.0e9, 0.0, 1.0, 0),
        "000005.SZ": ("种子", 2.0e9, 0.003, 2.0, 0),
    }
    enriched = root / "kline_daily_enriched"
    for i, d in enumerate(days):
        rows = []
        for sym, (_name, _shares, step, turnover, boards_last) in specs.items():
            close = 10.0 * (1.0 + step) ** i
            prev = 10.0 * (1.0 + step) ** (i - 1) if i > 0 else close
            rows.append({
                "symbol": sym,
                "date": d,
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "change_pct": close / prev - 1.0,
                "ma20": close,
                "volume": 1000.0,
                "amount": 1.0e8 * (1 + i * 0.01),
                "raw_close": close,
                "raw_high": close,
                "raw_low": close,
                "turnover_rate": turnover,
                "consecutive_limit_ups": boards_last if i == len(days) - 1 else 0,
                "consecutive_limit_downs": 0,
                "quote_ts": 0,
            })
        part = enriched / f"date={d.isoformat()}" / "part.parquet"
        part.parent.mkdir(parents=True, exist_ok=True)
        pl.DataFrame(rows).write_parquet(part)
    inst = root / "instruments" / "instruments.parquet"
    inst.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame([
        {"symbol": sym, "name": spec[0], "total_shares": spec[1], "float_shares": spec[1]}
        for sym, spec in specs.items()
    ]).write_parquet(inst)
    return days


def _repo(root):
    return SimpleNamespace(store=SimpleNamespace(data_dir=root))


# ===== 分类法与口径 =====


def test_real_taxonomy_is_valid():
    tax = lc.load_taxonomy()
    assert lc.validate_taxonomy(tax) == []
    assert len(tax["lines"]) >= 8
    assert sum(lc.LEADER_WEIGHTS.values()) == pytest.approx(1.0)
    assert sum(lc.HEAT_WEIGHTS.values()) == pytest.approx(1.0)


def test_invalid_taxonomy_reports_duplicates_and_missing_sources():
    tax = _taxonomy()
    line = tax["lines"][0]
    line["category"] = "不存在"
    line["chains"][0]["nodes"][0]["id"] = "t_industry"  # 与第二节点重复
    line["chains"][0]["nodes"][1].pop("industry_l2")
    line["chains"][0]["nodes"][1].pop("seeds")
    problems = lc.validate_taxonomy(tax)
    assert any("category" in p for p in problems)
    assert any("node id 重复" in p for p in problems)
    assert any("没有任何成分来源" in p for p in problems)


def test_pct_rank_values_handles_missing_and_ties():
    values = [10.0, None, 30.0, float("nan"), 20.0, 20.0]
    ranks = lc.pct_rank_values(values)
    assert ranks[1] == 0.0 and ranks[3] == 0.0
    assert ranks[0] == pytest.approx(1 / 4)
    assert ranks[2] == pytest.approx(1.0)
    assert ranks[4] == ranks[5] == pytest.approx((1 + 1.5) / 4)
    assert lc.pct_rank_values([None]) == [0.0]
    assert lc.pct_rank_values([5.0]) == [1.0]


def test_rank_by_heat_returns_bounded_scores_and_parts():
    parts = [
        {"avg_pct": 0.03, "up_ratio": 0.8, "limit_up_density": 0.1, "ret5": 0.05, "amount": 20.0},
        {"avg_pct": 0.01, "up_ratio": 0.4, "limit_up_density": 0.02, "ret5": 0.01, "amount": 19.0},
        {"avg_pct": None, "up_ratio": None, "limit_up_density": 0.0, "ret5": None, "amount": 18.0},
    ]
    out = lc.rank_by_heat(parts)
    assert len(out) == 3
    assert out[0]["heat_score"] > out[1]["heat_score"] > out[2]["heat_score"]
    for item in out:
        assert 0.0 <= item["heat_score"] <= 1.0
        assert all(0.0 <= v <= 1.0 for v in item["heat_parts"].values())


# ===== 成分构造 =====


def test_membership_aligns_industry_filters_full_symbols_and_adds_seeds(tmp_path, monkeypatch):
    monkeypatch.setattr(lc.rps_rotation, "_load_concept_map_df", _fake_maps)
    tax = _taxonomy()
    membership = lc.build_membership(_repo(tmp_path), tax)

    # 概念A 命中 000001.SZ / 000002.SZ，但 industry_l1=半导体 只留 000001.SZ；
    # 裸代码 000001 不能重复计数。
    assert membership["t_concept"]["_sym"].to_list() == ["000001.SZ"]
    # 行业 L2 半导体设备 = 000001 / 000003 / 000004；种子 000005 绕过行业对齐被并入
    assert set(membership["t_industry"]["_sym"].to_list()) == {
        "000001.SZ", "000003.SZ", "000004.SZ", "000005.SZ",
    }
    # exclude 去掉种子
    assert "000005.SZ" not in membership["t_excluded"]["_sym"].to_list()
    assert set(membership["t_excluded"]["_sym"].to_list()) == {"000001.SZ", "000003.SZ", "000004.SZ"}


# ===== 评分与角色 =====


def _snapshot_rows() -> list[dict]:
    return [
        # 市值最大、综合分最高 -> 核心龙头
        {"_sym": "A.SZ", "name": "甲", "price": 10.0, "close": 10.0, "change_pct": 0.02,
         "amount": 5.0e8, "turnover_rate": 4.0, "boards": 0, "ret5": 0.03, "ret20": 0.10,
         "market_cap": 5.0e10, "float_market_cap": 4.0e10},
        # 市值排前 3 的候选，但综合分略低
        {"_sym": "B.SZ", "name": "乙", "price": 10.0, "close": 10.0, "change_pct": -0.01,
         "amount": 4.0e8, "turnover_rate": 2.0, "boards": 0, "ret5": 0.0, "ret20": 0.05,
         "market_cap": 4.0e10, "float_market_cap": 3.0e10},
        {"_sym": "C.SZ", "name": "丙", "price": 10.0, "close": 10.0, "change_pct": 0.0,
         "amount": 3.0e8, "turnover_rate": 1.0, "boards": 0, "ret5": 0.0, "ret20": 0.0,
         "market_cap": 3.0e10, "float_market_cap": 2.0e10},
        # 市值不在前 3（候选池外），但当日连板最高 -> 只能是先锋，不能当龙头
        {"_sym": "D.SZ", "name": "丁", "price": 10.0, "close": 10.0, "change_pct": 0.10,
         "amount": 6.0e8, "turnover_rate": 10.0, "boards": 3, "ret5": 0.20, "ret20": 0.50,
         "market_cap": 1.0e10, "float_market_cap": 0.8e10},
    ]


def test_roles_are_mutually_exclusive_and_leader_comes_from_cap_candidates():
    snap = pl.DataFrame(_snapshot_rows())
    members = pl.DataFrame({"_sym": ["A.SZ", "B.SZ", "C.SZ", "D.SZ"]})
    scored = lc.score_node_stocks(members, snap)
    roles = lc.pick_roles(scored)
    assert [r["role"] for r in roles] == ["leader", "core", "pioneer"]
    assert roles[0]["symbol"] == "A.SZ"
    assert roles[1]["symbol"] == "D.SZ"  # 中军 = 其余成交额最大
    assert roles[2]["symbol"] == "C.SZ"  # 先锋 = 其余连板/涨幅最高（剩余里 C 当日最强）
    assert len({r["symbol"] for r in roles}) == 3
    assert lc.leader_candidate_count(4) == 3
    assert lc.leader_candidate_count(2) == 2
    assert lc.leader_candidate_count(1) == 1
    assert lc.leader_candidate_count(60) == 10


def test_roles_leader_is_not_the_limit_up_stock_outside_candidate_pool():
    snap = pl.DataFrame(_snapshot_rows())
    members = pl.DataFrame({"_sym": ["A.SZ", "B.SZ", "C.SZ", "D.SZ"]})
    scored = lc.score_node_stocks(members, snap)
    leader = lc.pick_roles(scored)[0]
    assert leader["symbol"] != "D.SZ"
    assert leader["parts"]["market_cap"] == pytest.approx(1.0)


def test_stats_from_frame_keeps_missing_as_null_and_units_passthrough():
    df = pl.DataFrame({
        "_sym": ["A.SZ", "B.SZ", "C.SZ"],
        "change_pct": [0.02, -0.01, None],
        "boards": [1, 0, 0],
        "amount": [1.0e8, 2.0e8, None],
        "turnover_rate": [5.0, 1.0, None],
        "ret5": [0.05, None, None],
        "ret20": [None, None, None],
    })
    stats = lc.stats_from_frame(df)
    assert stats["member_count"] == 3
    assert stats["up_count"] == 1 and stats["down_count"] == 1
    assert stats["up_ratio"] == pytest.approx(1 / 3)
    assert stats["avg_pct"] == pytest.approx(0.005)
    assert stats["median_pct"] == pytest.approx(0.005)
    assert stats["limit_up_count"] == 1 and stats["max_boards"] == 1
    assert stats["total_amount"] == pytest.approx(3.0e8)
    assert stats["ret5"] == pytest.approx(0.05)
    assert stats["ret20"] is None  # 全缺失不补 0
    assert lc.stats_from_frame(pl.DataFrame())["avg_pct"] is None


# ===== 端到端（合成 25 个交易日） =====


def _patch_taxonomy(monkeypatch, tax: dict | None = None):
    monkeypatch.setattr(lc.rps_rotation, "_load_concept_map_df", _fake_maps)
    monkeypatch.setattr(lc, "load_taxonomy", lambda path=None: tax or _taxonomy())
    monkeypatch.setattr(lc, "MIN_HOT_CONCEPT_MEMBERS", 2)
    monkeypatch.setattr(lc, "HOT_CONCEPT_LIMIT", 5)


def test_build_end_to_end_returns_expected_leader_and_metrics(tmp_path, monkeypatch):
    days = _write_dataset(tmp_path)
    _patch_taxonomy(monkeypatch)
    payload = lc.build_leader_chain(_repo(tmp_path))
    assert payload["state"] == "ok"
    assert payload["as_of"] == days[-1].isoformat()
    assert payload["prev_as_of"] == days[-2].isoformat()
    assert payload["summary"]["lines"] == 1
    assert payload["summary"]["nodes"] == 3
    assert payload["membership_as_of"] is None  # 合成数据没有 ext 表
    line = payload["lines"][0]
    assert line["name"] == "测试主线"
    assert line["heat_rank"] == 1
    nodes = line["chains"][0]["nodes"]

    # 节点 1：概念A ∩ 半导体 = 000001.SZ；ST 不在成员里
    n1 = nodes[0]
    assert n1["membership_count"] == 1
    assert n1["member_count"] == 1
    assert n1["leaders"][0]["symbol"] == "000001.SZ"
    assert n1["leaders"][0]["role"] == "leader"
    # change_pct 为小数、turnover_rate 为百分数值，原样透传
    assert n1["leaders"][0]["change_pct"] == pytest.approx(0.004)
    assert n1["leaders"][0]["turnover_rate"] == pytest.approx(3.0)
    assert n1["leaders"][0]["price"] == pytest.approx(10.0 * 1.004 ** 24)
    assert n1["leaders"][0]["ret20"] == pytest.approx(1.004 ** 20 - 1.0)

    # 节点 2：行业 L2 + seeds；ST 过滤掉但种子等其余保留
    n2 = nodes[1]
    assert n2["member_count"] == 4 - 1  # 000001/000003/000005；000004 是 ST
    assert n2["leaders"][0]["symbol"] == "000001.SZ"
    # 数值断言：等权平均 = 三只股票当日涨幅均值
    expected_avg = (0.004 + 0.002 + 0.003) / 3
    assert n2["avg_pct"] == pytest.approx(expected_avg)
    assert n2["membership_count"] == 4

    # 未归类热点：概念B 出现；已用的概念A 与宽基「融资融券」不出现
    hot_names = [h["name"] for h in payload["unmapped_hot"]]
    assert "概念B" in hot_names
    assert "概念A" not in hot_names
    assert "融资融券" not in hot_names
    concept_b = next(h for h in payload["unmapped_hot"] if h["name"] == "概念B")
    assert concept_b["stats"]["member_count"] == 3
    assert concept_b["leaders"][0]["role"] == "leader"


def test_build_as_of_is_strict_and_does_not_fall_back(tmp_path, monkeypatch):
    days = _write_dataset(tmp_path)
    _patch_taxonomy(monkeypatch)
    repo = _repo(tmp_path)
    hist = lc.build_leader_chain(repo, days[10])
    assert hist["state"] == "ok" and hist["as_of"] == days[10].isoformat()
    # 第 10 个交易日之前不足 20 日 → ret20 不补 0
    first = lc.build_leader_chain(repo, days[0])
    assert first["as_of"] == days[0].isoformat()
    assert first["lines"][0]["stats"]["ret20"] is None
    missing = lc.build_leader_chain(repo, date(2026, 10, 1))
    assert missing["state"] == "no_data"
    assert missing["as_of"] == "2026-10-01"
    assert missing["lines"] == []


def test_build_without_kline_dir_reports_no_data(tmp_path, monkeypatch):
    _patch_taxonomy(monkeypatch)
    payload = lc.build_leader_chain(_repo(tmp_path))
    assert payload["state"] == "no_data"
    assert payload["lines"] == []
    assert "日分区" in payload["reason"]


def test_build_cache_can_be_invalidated(tmp_path, monkeypatch):
    _write_dataset(tmp_path)
    _patch_taxonomy(monkeypatch)
    repo = _repo(tmp_path)
    first = lc.build_leader_chain(repo)
    second = lc.build_leader_chain(repo)
    assert first is second  # 60s 缓存命中返回同一对象
    lc.invalidate_cache()
    third = lc.build_leader_chain(repo)
    assert third is not first
    assert third["as_of"] == first["as_of"]


# ===== 回放脚本 =====


def test_replay_outputs_horizons_and_uses_forward_returns(tmp_path, monkeypatch):
    days = _write_dataset(tmp_path, n_days=25)
    _patch_taxonomy(monkeypatch)
    payload = replay.run_replay(tmp_path, days=3)
    assert payload["as_of"] == days[4].isoformat()
    assert payload["window"]["signals"] == 3
    assert payload["window"]["forward_to"] == days[-1].isoformat()
    for h in ("1", "5", "20"):
        leader = payload["horizons"][h]["leader"]
        assert leader["samples"] > 0
        assert leader["excess_vs_node"] == pytest.approx(
            leader["role_mean"] - leader["node_ew_mean"], abs=2e-5
        )
        assert leader["win_rate_vs_node"] is not None
        # 合成数据里 000001.SZ 每天涨得更快：龙头未来收益应高于节点等权
        assert leader["excess_vs_node"] > 0
    # 没有前瞻未来数据时写产物也不应崩溃：由 run_replay 的窗口保证
    target = replay._write(tmp_path, payload)
    assert target.is_file()
    assert lc.load_validation(tmp_path)["as_of"] == payload["as_of"]


# ===== 路由契约 =====


def test_route_parses_as_of_and_passes_repo(monkeypatch):
    seen: dict = {}

    def fake_build(repo, as_of=None):
        seen["repo"] = repo
        seen["as_of"] = as_of
        return {"state": "ok", "as_of": as_of.isoformat() if as_of else None}

    monkeypatch.setattr(lc, "build_leader_chain", fake_build)
    app = FastAPI()
    app.include_router(build_router())
    repo = object()
    app.state.repo = repo
    client = TestClient(app)

    res = client.get("/api/leader-chain?as_of=2026-12-16")
    assert res.status_code == 200
    assert res.json() == {"state": "ok", "as_of": "2026-12-16"}
    assert seen["repo"] is repo and seen["as_of"] == date(2026, 12, 16)

    seen.clear()
    res = client.get("/api/leader-chain")
    assert res.status_code == 200
    assert seen["as_of"] is None

    bad = client.get("/api/leader-chain?as_of=2026-13-99")
    assert bad.status_code == 422
    assert "as_of" in str(bad.json()["detail"])
