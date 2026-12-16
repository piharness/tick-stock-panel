"""行业 ETF 策略读数 API —— 只读产出物，不重算。

产出者是 `analysis/etf_intraday.py`（盘后 CLI），落盘在
`DATA_DIR/etf_intraday/latest.json`。本路由只做两件事：读盘 + 报新鲜度。
2026-12-16 起 latest.json 只含策略信号与买点标的（`today` / `etf_pool` /
`research.lifecycle`），不再生成预算、下单、意向等执行字段；`prereg` 与 `vol`
端点保留为账户/研究层参考，`/etf-intraday` 策略页不再依赖 prereg。

为什么不在后端算：同一个「14:45 比收盘便宜 8bp」如果在 API 里再算一遍，
页面与 `analysis/etf_intraday.py` 的产出就会有两个答案（本仓母题 #1，
/etf-watch 与 /regime 都踩过）。口径的唯一定义点在 analysis 脚本。

GET /api/etf-intraday → 最新一份读数（含 data_date / daily_last / lag_sessions）
GET /api/etf-intraday/holdings → ETF 前十大重仓股
GET /api/etf-intraday/prereg → 前向预注册实验（协议 + 基线 + 进度，参考）
GET /api/etf-intraday/vol → 期权定价位置（ATM IV 分位 + 20 日跟踪波动，参考）
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.config import settings

router = APIRouter(prefix="/api/etf-intraday", tags=["etf-intraday"])

# 进程内按 (路径, mtime, size) 缓存：文件没变就不重复解析 100KB+ JSON。
# 不能用「首次读入后常驻」——盘后脚本会在进程存活期间覆盖文件。
# 必须是 **按路径分开** 的字典：两个端点（latest / holdings）共用同一个槽位时，
# 交替请求会每次都从对方那里把自己挤掉，缓存命中率恒为 0。
_cache: dict[str, tuple[str, dict]] = {}


def _root(request: Request) -> Path:
    override = getattr(request.app.state, "data_dir", None)
    return Path(override) if override else Path(settings.data_dir)


def _load(path: Path, label: str, cmd: str) -> dict:
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail=(
                f"还没有{label}（{path.name} 不存在）："
                f"先跑 `backend/.venv/Scripts/python.exe {cmd}`"
            ),
        )
    st = path.stat()
    stamp = f"{st.st_mtime_ns}|{st.st_size}"
    hit = _cache.get(str(path))
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail=f"读数不是合法 JSON：{exc}") from exc
    _cache[str(path)] = (stamp, data)
    return data


@router.get("")
def get_etf_intraday(request: Request) -> dict:
    """最新读数。字段原样透传，不改写、不补齐 —— 页面要能看见「缺什么」。"""
    return _load(_root(request) / "etf_intraday" / "latest.json",
                 "行业 ETF 日内读数", "analysis/etf_intraday.py")


@router.get("/holdings")
def get_holdings(request: Request) -> dict:
    """ETF 前十大重仓股（天天基金，按占比降序、无权重数值）。

    单独一个端点、单独一个产出脚本：抓取要联网，不能让它拖垮盘后必跑的产出链。
    """
    return _load(_root(request) / "etf_intraday" / "holdings.json",
                 "ETF 前十大重仓股", "analysis/etf_holdings.py")


@router.get("/vol")
def get_vol(request: Request) -> dict:
    """期权定价位置：ATM 隐含波动率的历史分位，与它相对 20 日跟踪波动的比价。

    产出者是 `analysis/etf_opt_vol.py`（读 `data/option_iv/chain.parquet` 算好落盘）。
    为什么不在 API 里算：IV 的插值口径与分位窗口是**判断的一部分**，
    放在后端算会出现「页面一个分位、脚本另一个分位」（本仓母题 #1）。
    """
    return _load(_root(request) / "etf_intraday" / "vol.json",
                 "波动定价读数", "analysis/etf_opt_vol.py")


@router.get("/prereg")
def get_prereg(request: Request) -> dict:
    """前向预注册实验「全 20 日 vs 3 核心 + 3 卫星」。

    为什么单独端点、不去改 `latest.json` 的产出脚本：协议是**封签的**
    （sha256 先写死，样本进来后才谈结论），它的产出者是独立盘后任务
    `analysis/etf_prereg_forward.py`，与 `etf_intraday.py` 无关。把它塞进
    latest.json 会让「协议」与「日读数」共用一次构建，协议就随行情改写了 ——
    那正是预注册要防的「边看边改口径」。

    两个文件、两种时点：
      - `etf_watch/prereg_20_vs_3x3.json`：协议、基线、OOS 干跑、预注册裁决（封签时写）；
      - `etf_watch/prereg_20_vs_3x3_forward.json`：前向进度（盘后任务每次刷新）。
    协议缺失 = 没有实验（404）；进度缺失 = 还没开始收账，**不是错误**，
    封签落盘与第一次记账本来就是两个时点。
    """
    root = _root(request)
    proto_path = root / "etf_watch" / "prereg_20_vs_3x3.json"
    proto = _load(proto_path, "前向预注册协议",
                  "analysis/etf_prereg_20_vs_3x3.py")
    out = dict(proto)
    fwd_path = root / "etf_watch" / "prereg_20_vs_3x3_forward.json"
    out["forward"] = _load(fwd_path, "前向预注册进度",
                           "analysis/etf_prereg_forward.py") if fwd_path.exists() else None
    return out
