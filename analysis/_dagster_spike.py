"""Dagster 接管日频主链的隔离 spike（只读生产数据 + 独立 venv）。

本脚本不改任何生产代码、不写生产数据。它只回答三组可证伪问题：

  A. 5320 个「交易日分区」能否直接用 Dagster 内建分区定义表达；
  B. on_missing()/RetryPolicy/DataVersion 能否替代现有四份状态定义；
  C. 5320×3 的物化元数据在 SQLite 下的写入与查询代价。

运行（在隔离 venv 中）：

    data/.scratch/dagster-spike-20261130/.venv/Scripts/python.exe \\
        analysis/_dagster_spike.py --semantics
    data/.scratch/dagster-spike-20261130/.venv/Scripts/python.exe \\
        analysis/_dagster_spike.py --scale [--partitions-file <path>]

结论以 JSON 打印到 stdout；实例/元数据全部落在 data/.scratch/dagster-spike-20261130/。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys
import time
import warnings
from pathlib import Path

import dagster as dg

logging.getLogger("dagster").setLevel(logging.WARNING)
warnings.filterwarnings("ignore")

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRATCH = REPO_ROOT / "data" / ".scratch" / "dagster-spike-20261130"


# ───────────────────────── 工具 ─────────────────────────

def _instance(sub: str) -> dg.DagsterInstance:
    tmp = SCRATCH / sub
    tmp.mkdir(parents=True, exist_ok=True)
    return dg.DagsterInstance.local_temp(tempdir=str(tmp))


def _report(instance: dg.DagsterInstance, key: str, partition: str | None) -> None:
    instance.report_runless_asset_event(
        dg.AssetMaterialization(asset_key=key, partition=partition)
    )


def _dump(name: str, payload: dict) -> None:
    print(json.dumps({name: payload}, ensure_ascii=False, default=str))


# ───────────────────────── A. 分区定义 ─────────────────────────

def partition_count_probe() -> dict:
    """DailyPartitionsDefinition 产生的是日历日，不是交易日。"""
    daily = dg.DailyPartitionsDefinition(start_date="2005-01-04", end_date="2026-11-30")
    now = dt.datetime(2026, 11, 30, 15, 0)
    keys = daily.get_partition_keys(current_time=now)
    cal_days = (dt.date(2026, 11, 30) - dt.date(2005, 1, 4)).days + 1
    return {
        "daily_partitions_keys": len(keys),
        "calendar_days_in_range": cal_days,
        "trading_days_on_disk": 5320,
        "verdict": "DailyPartitionsDefinition 按日历日分区，必须改用交易历（自定义或 Static）",
    }


# ───────────────────────── B. on_missing 语义 ─────────────────────────

def _daily_parts() -> dg.DailyPartitionsDefinition:
    return dg.DailyPartitionsDefinition(start_date="2026-01-01", end_date="2026-01-04")


def on_missing_probes() -> dict:
    out: dict = {}

    # B1: 默认只补最新分区，且不追溯启用前的历史缺口
    parts = _daily_parts()

    @dg.asset(partitions_def=parts)
    def up(): ...

    @dg.asset(partitions_def=parts, deps=[up],
              automation_condition=dg.AutomationCondition.on_missing())
    def dn(): ...

    inst = _instance("semantics-b1")
    for d in ("2026-01-01", "2026-01-02", "2026-01-03"):
        _report(inst, "up", d)
    for d in ("2026-01-01", "2026-01-03"):
        _report(inst, "dn", d)  # 缺 01-02
    r = dg.evaluate_automation_conditions(
        defs=[up, dn], instance=inst,
        evaluation_time=dt.datetime(2026, 1, 4, 12, 0),
    )
    out["B1_default_ignores_historical_gap"] = {
        "missing_partition": "2026-01-02",
        "requested": sorted(r.get_requested_partitions(dg.AssetKey("dn"))),
        "verdict": "0 请求 => 默认不补历史缺口（最新分区 01-03 已物化）",
    }

    # B2: 去掉 in_latest_time_window + 重写 handled 后才能补历史
    catchup = (dg.AutomationCondition.on_missing()
               .without(dg.AutomationCondition.in_latest_time_window())
               .replace("handled", dg.AutomationCondition.newly_requested()
                        | dg.AutomationCondition.newly_updated()))

    @dg.asset(partitions_def=parts, deps=[up], automation_condition=catchup)
    def dn2(): ...

    inst2 = _instance("semantics-b2")
    for d in ("2026-01-01", "2026-01-02", "2026-01-03"):
        _report(inst2, "up", d)
    _report(inst2, "dn2", "2026-01-01")
    r2 = dg.evaluate_automation_conditions(
        defs=[up, dn2], instance=inst2,
        evaluation_time=dt.datetime(2026, 1, 4, 12, 0),
    )
    out["B2_custom_catchup_requests_history"] = {
        "requested": sorted(r2.get_requested_partitions(dg.AssetKey("dn2"))),
    }

    # B3: 迟到数据——静态分区下，上游晚到后 on_missing 是否补齐缺失分区
    parts3 = dg.StaticPartitionsDefinition(["2026-01-01", "2026-01-02"])

    @dg.asset(partitions_def=parts3)
    def up3(): ...

    @dg.asset(partitions_def=parts3, deps=[up3],
              automation_condition=dg.AutomationCondition.on_missing())
    def dn3(): ...

    inst3 = _instance("semantics-b3")
    _report(inst3, "up3", "2026-01-01")
    _report(inst3, "dn3", "2026-01-01")
    r_a = dg.evaluate_automation_conditions(defs=[up3, dn3], instance=inst3)
    # 上游 01-02 晚到，下游 01-02 缺失
    _report(inst3, "up3", "2026-01-02")
    r_b = dg.evaluate_automation_conditions(
        defs=[up3, dn3], instance=inst3, cursor=r_a.cursor)
    out["B3_late_arrival_static"] = {
        "before_upstream_arrives": sorted(r_a.get_requested_partitions(dg.AssetKey("dn3"))),
        "after_upstream_arrives": sorted(r_b.get_requested_partitions(dg.AssetKey("dn3"))),
    }

    # B4: 失败后不自动重试（on_missing 只在「变缺」时触发一次）
    parts4 = dg.StaticPartitionsDefinition(["2026-01-01"])

    @dg.asset(partitions_def=parts4)
    def up4(): ...

    @dg.asset(partitions_def=parts4, deps=[up4],
              automation_condition=dg.AutomationCondition.on_missing())
    def fail4():  # pragma: no cover
        raise RuntimeError("boom")

    inst4 = _instance("semantics-b4")
    _report(inst4, "up4", "2026-01-01")
    r4a = dg.evaluate_automation_conditions(defs=[up4, fail4], instance=inst4)
    req_a = sorted(r4a.get_requested_partitions(dg.AssetKey("fail4")))
    # 执行一次失败物化
    try:
        dg.materialize([fail4], instance=inst4, partition_key="2026-01-01",
                       raise_on_error=False)
    except Exception as e:  # noqa: BLE001
        out["B4_materialize_error"] = type(e).__name__
    r4b = dg.evaluate_automation_conditions(
        defs=[up4, fail4], instance=inst4, cursor=r4a.cursor)
    out["B4_failed_not_auto_retried"] = {
        "first_tick_requested": req_a,
        "after_failure_requested": sorted(r4b.get_requested_partitions(dg.AssetKey("fail4"))),
        "verdict": "第二次 0 请求 => 失败恢复不属于 on_missing，需 RetryPolicy",
    }

    return out


# ───────────────────────── C. RetryPolicy 独立层 ─────────────────────────

def retry_probe() -> dict:
    calls = {"n": 0}

    @dg.asset(retry_policy=dg.RetryPolicy(max_retries=2, delay=0.0))
    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("transient")
        return calls["n"]

    inst = _instance("semantics-c")
    res = dg.materialize([flaky], instance=inst, raise_on_error=False)
    return {
        "attempts": calls["n"],
        "run_success": res.success,
        "verdict": "RetryPolicy 是独立于自动化条件的失败恢复层",
    }


# ───────────────────────── D. DataVersion / eager ─────────────────────────

def dataversion_probe() -> dict:
    src_val = {"v": "v1"}

    @dg.asset
    def src():
        return dg.Output(src_val["v"], data_version=dg.DataVersion(src_val["v"]))

    @dg.asset(deps=[src], automation_condition=dg.AutomationCondition.eager())
    def eager_down(): ...

    versioned_cond = dg.AutomationCondition.eager().replace(
        "any_deps_updated",
        dg.AutomationCondition.any_deps_updated().replace(
            "newly_updated", dg.AutomationCondition.data_version_changed(),
        ),
    )

    @dg.asset(deps=[src], automation_condition=versioned_cond)
    def versioned_down(): ...

    inst = _instance("semantics-d")
    out: dict = {}

    r0 = dg.evaluate_automation_conditions(defs=[src, eager_down, versioned_down], instance=inst)
    out["D0_before_any"] = r0.total_requested

    dg.materialize([src], instance=inst)
    r1 = dg.evaluate_automation_conditions(
        defs=[src, eager_down, versioned_down], instance=inst, cursor=r0.cursor)
    out["D1_after_src_v1"] = {
        "eager": r1.get_num_requested(dg.AssetKey("eager_down")),
        "versioned": r1.get_num_requested(dg.AssetKey("versioned_down")),
    }

    dg.materialize([eager_down, versioned_down], instance=inst)
    r2 = dg.evaluate_automation_conditions(
        defs=[src, eager_down, versioned_down], instance=inst, cursor=r1.cursor)
    out["D2_settled"] = r2.total_requested

    # 同版本重写 src
    dg.materialize([src], instance=inst)
    r3 = dg.evaluate_automation_conditions(
        defs=[src, eager_down, versioned_down], instance=inst, cursor=r2.cursor)
    out["D3_same_version_rewrite"] = {
        "eager": r3.get_num_requested(dg.AssetKey("eager_down")),
        "versioned": r3.get_num_requested(dg.AssetKey("versioned_down")),
        "verdict": "默认 eager 不理会 DataVersion；只有显式换成 data_version_changed 才会跳过同版本",
    }

    dg.materialize([eager_down, versioned_down], instance=inst)
    r4 = dg.evaluate_automation_conditions(
        defs=[src, eager_down, versioned_down], instance=inst, cursor=r3.cursor)
    src_val["v"] = "v2"
    dg.materialize([src], instance=inst)
    r5 = dg.evaluate_automation_conditions(
        defs=[src, eager_down, versioned_down], instance=inst, cursor=r4.cursor)
    out["D4_version_bump"] = {
        "eager": r5.get_num_requested(dg.AssetKey("eager_down")),
        "versioned": r5.get_num_requested(dg.AssetKey("versioned_down")),
    }
    return out


# ───────────────────────── C2. 规模 / SQLite ─────────────────────────

def _load_trading_dates(path: str | None) -> list[str]:
    if path:
        return sorted(p.read_text(encoding="utf-8").split())
    root = REPO_ROOT / "data" / "kline_daily_enriched"
    ds = sorted(
        p.name[5:] for p in root.glob("date=*") if (p / "part.parquet").is_file()
    )
    if not ds:
        raise SystemExit("未找到生产 enriched 分区；请用 --partitions-file 指定")
    return ds


def scale_probe(partitions_file: str | None, skip_seed: bool) -> dict:
    dates = _load_trading_dates(partitions_file)
    parts = dg.StaticPartitionsDefinition(dates)
    keys = [dg.AssetKey("spike_enriched"), dg.AssetKey("spike_regime"),
            dg.AssetKey("spike_decision")]

    @dg.asset(partitions_def=parts)
    def spike_enriched(): ...

    @dg.asset(partitions_def=parts, deps=[spike_enriched])
    def spike_regime(): ...

    @dg.asset(partitions_def=parts, deps=[spike_regime])
    def spike_decision(): ...

    inst = _instance("scale")
    out: dict = {"partitions": len(dates), "assets": len(keys)}

    if not skip_seed:
        t0 = time.perf_counter()
        n = 0
        for k in keys:
            for d in dates:
                _report(inst, k.to_string(), d)
                n += 1
        dt_sec = time.perf_counter() - t0
        out["seed_events"] = n
        out["seed_seconds"] = round(dt_sec, 2)
        out["seed_eps"] = round(n / dt_sec, 1)

    # SQLite 文件大小
    inst_dir = SCRATCH / "scale"
    total = sum(f.stat().st_size for f in inst_dir.rglob("*") if f.is_file())
    out["instance_bytes"] = total
    out["instance_mib"] = round(total / 1024 / 1024, 2)

    # 查询代价：一次资产分区状态查询（模拟 UI 首屏）
    t1 = time.perf_counter()
    n_rec = 0
    for k in keys:
        recs = inst.get_asset_records([k])
        n_rec += len(recs)
    q_sec = time.perf_counter() - t1
    out["asset_records"] = n_rec
    out["query_seconds"] = round(q_sec, 3)

    # 单个资产的分区状态（最新物化事件按分区）
    t2 = time.perf_counter()
    count = inst.get_event_records(
        dg.EventRecordsFilter(
            asset_key=keys[0],
            event_type=dg.DagsterEventType.ASSET_MATERIALIZATION,
        ),
        limit=100_000,
    )
    q2 = time.perf_counter() - t2
    out["event_records_count"] = len(count)
    out["event_query_seconds"] = round(q2, 3)

    return out


# ───────────────────────── 入口 ─────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--semantics", action="store_true")
    ap.add_argument("--scale", action="store_true")
    ap.add_argument("--partitions-file", default=None)
    ap.add_argument("--skip-seed", action="store_true")
    args = ap.parse_args()

    if not args.semantics and not args.scale:
        ap.error("至少给一个 --semantics 或 --scale")

    if args.semantics:
        _dump("A_partition_count", partition_count_probe())
        _dump("B_on_missing", on_missing_probes())
        _dump("C_retry", retry_probe())
        _dump("D_dataversion", dataversion_probe())

    if args.scale:
        _dump("E_scale", scale_probe(args.partitions_file, args.skip_seed))


if __name__ == "__main__":
    sys.exit(main())
