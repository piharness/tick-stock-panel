"""盘后预计算的生命周期面板：5 指数 × 5 阈值 = 25 份 payload。

## 为什么要有它

`/lifecycle` 每切一次指数或阈值，后台就要重算一条「一次 ZigZag + 8 次 `Lifecycle`
+ 宽度快照」的链。容器内实测冷启 **3.9–6.1s**（其中 5s 是宽度快照的目录列举，
已单独修成 14ms），25 个组合没有一个是热的。盘后把它们算一次落盘，请求只剩
「读 json + 比一次 stat」。

## 新鲜度只比 stat

payload 是 `index_history/{symbol}.parquet` 的**纯函数**（`breadth` 除外：它按
`kline_daily_enriched` 的最新分区走，所以本模块**不存**它，由请求时注入）。
于是「这份 payload 还成立吗」= 「那份 parquet 还是不是同一份文件」，用
`(mtime_ns, size)` 回答即可。

不做两件事：
- **不取最新分区/不读 parquet 判断是否过期** —— 挂载盘上一次 open 就是毫秒级；
- **不算文件哈希** —— 那要整文件读，比重新算还贵。

## 与 reconciler 的分工

`app/jobs/daily_pipeline._lifecycle_board_reconciler_item` 在「行情已齐」后产出；
`market_lifecycle.build()` 命中就用，不命中就现场算（结果一样，只是慢）。
没有 cron：这份产物只有一个消费者（一个页面），晚十分钟没有任何下游会等它。
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path

from app.services.fs_utils import atomic_write_text

#: 页面顶栏能选的指数（与 market_lifecycle.INDEX_NAME 同源）。
BOARD_SYMBOLS: tuple[str, ...] = (
    "000001.SH", "000300.SH", "000905.SH", "000852.SH", "399006.SZ",
)
#: 页面顶栏能选的阈值（20 / 22.5 / 25 / 27.5 / 30）。
BOARD_THRESHOLDS: tuple[float, ...] = (0.20, 0.225, 0.25, 0.275, 0.30)
#: payload / 条目结构变了就 +1，旧文件自动作废（不要靠 mtime 猜）。
#: v2：条目 `inputs` 增加 `code`（口径代码的 stat），否则「改了逻辑没改数据」时面板会
#: 带着旧口径服务到第二天。
SCHEMA_VERSION = 2

_FILE_NAME = "lifecycle_board.json"
_LOCK = threading.Lock()
#: (路径, mtime_ns, size) → 解析后的文档。700KB JSON 在挂载盘上每次 parse 约 10ms。
_MEMO: dict[tuple[str, int, int], dict] = {}


def board_path(data_dir: Path) -> Path:
    return Path(data_dir) / "user_data" / _FILE_NAME


def board_peer(symbol: str) -> str:
    """预计算用的对照指数。必须与页面 `peerSym` 的规则一致，否则 key 对不上。

    上证 ↔ 中证500 是这一页唯一有意义的「大票 vs 中小票」对照；其余指数一律对上证。
    """
    return "000905.SH" if symbol == "000001.SH" else "000001.SH"


def entry_key(symbol: str, peer: str, threshold: float) -> str:
    return f"{symbol}|{peer}|{threshold:.3f}"


def file_stamp(data_dir: Path, symbol: str) -> list[int] | None:
    """`index_history` 的 stat 指纹。取不到 = None（调用方按「不新鲜」处理）。"""
    p = Path(data_dir) / "index_history" / f"{symbol}.parquet"
    try:
        st = p.stat()
    except OSError:
        return None
    return [st.st_mtime_ns, st.st_size]


def code_stamp() -> list[int]:
    """口径代码的 stat 指纹：面板数字是这两个文件的函数，改代码就该整块作废。

    只比 index parquet 时有一个盲区：**逻辑改了、数据没变**，面板会带着旧口径继续
    服务到第二天（部署在盘中或盘前的窗口越长，越像「上次的结论还在这」）。两个 stat
    换掉这个窗口，代价 2ms。
    """
    stamp: list[int] = []
    for name in ("lifecycle_board.py", "market_lifecycle.py"):
        try:
            st = (Path(__file__).parent / name).stat()
        except OSError:
            return []
        stamp.extend([st.st_mtime_ns, st.st_size])
    return stamp


def _memo_key(path: Path) -> tuple[str, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (str(path), st.st_mtime_ns, st.st_size)


def load(data_dir: Path) -> dict | None:
    """读面板（按文件 stat 记忆化）。任何异常都返回 None —— 坏的缓存等于没有缓存。"""
    path = board_path(data_dir)
    key = _memo_key(path)
    if key is None:
        return None
    hit = _MEMO.get(key)
    if hit is not None:
        return hit
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("version") != SCHEMA_VERSION:
        return None
    if not isinstance(doc.get("boards"), dict):
        return None
    with _LOCK:
        _MEMO.clear()
        _MEMO[key] = doc
    return doc


def lookup(data_dir: Path, symbol: str, peer: str, threshold: float) -> dict | None:
    """命中返回该组合的条目；key 不在、或 parquet 已经不是同一份，都返回 None。"""
    doc = load(data_dir)
    if doc is None:
        return None
    entry = doc["boards"].get(entry_key(symbol, peer, threshold))
    if not isinstance(entry, dict):
        return None
    want = {
        "symbol": file_stamp(data_dir, symbol),
        "peer": file_stamp(data_dir, peer),
        "code": code_stamp(),
    }
    if any(v is None for v in want.values()) or entry.get("inputs") != want:
        return None
    payload = entry.get("payload")
    return payload if isinstance(payload, dict) else None


def write(data_dir: Path, entries: dict[str, dict], as_of: str | None) -> Path:
    doc = {
        "version": SCHEMA_VERSION,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "as_of": as_of,
        # 顶层也记一份代码指纹：reconciler 的 verify 用它判断「面板是不是这套代码算的」。
        "code": code_stamp(),
        "symbols": list(BOARD_SYMBOLS),
        "thresholds": list(BOARD_THRESHOLDS),
        "boards": entries,
    }
    path = board_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
    return path


def build(data_dir: Path) -> dict:
    """算完 25 个组合并落盘。返回 `{entries, as_of, elapsed_s}` 供 job 打日志。

    每个指数的 5 个阈值共用一份 `Lifecycle` 池：`position_precision` 的 5 档投票和
    `threshold_sweep` 的 3 档扫描都从池里取，不再各建一遍（25 次 → 5 次构造）。
    """
    from app.services import market_lifecycle as ml

    started = time.time()
    entries: dict[str, dict] = {}
    as_of: str | None = None
    for symbol in BOARD_SYMBOLS:
        frame = ml._load(Path(data_dir), symbol)
        if frame is None or frame.height < 500:
            continue
        peer = board_peer(symbol)
        pool = {thr: ml.Lifecycle(symbol, frame, thr) for thr in BOARD_THRESHOLDS}
        for thr, lc in pool.items():
            payload = ml.build(
                data_dir, symbol, peer=peer, threshold=thr,
                pool=pool, allow_board=False,
            )
            if not payload.get("available"):
                continue
            day = payload.get("as_of")
            if day and (as_of is None or day > as_of):
                as_of = day
            # breadth 不进面板：它按 enriched 分区走，跟 index parquet 不同步。
            # 存进去就会在第二天早上悄悄变成「昨天的宽度」。
            stored = dict(payload)
            stored["breadth"] = None
            entries[entry_key(symbol, peer, thr)] = {
                "symbol": symbol,
                "peer": peer,
                "threshold": thr,
                "as_of": day,
                "inputs": {
                    "symbol": file_stamp(Path(data_dir), symbol),
                    "peer": file_stamp(Path(data_dir), peer),
                    "code": code_stamp(),
                },
                "payload": stored,
            }
    if entries:
        write(Path(data_dir), entries, as_of)
    return {"entries": len(entries), "as_of": as_of, "elapsed_s": round(time.time() - started, 2)}
