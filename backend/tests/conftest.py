"""测试进程不许碰生产证据目录。

`stall_capture` 默认把栈写进 `<data_dir>/logs/stalls/`，而 `data/logs/stalls/`
是判断「冻结卡在哪一行」的唯一原始证据。看门狗测试故意让探针失败，于是每跑
一次测试就往那个目录塞一张假栈 —— 2026-11-30 22:00 的第一次验证就这样塞了
两张 `RuntimeError('wedge')` 桩栈（220059、220115），第二天要读的「现场」
里混着测试产物，等于让证据本身不可信。

这里统一改道每个测试自己的 `tmp_path`：需要断言的测试照旧自己 configure，
但"忘了 configure"不再意味着写生产。`configure()` 同时会清掉 20s 限速，
测试之间不会互相吞掉落盘。

同一个教训还有第三处：`app.main` 在**导入期**给 root logger 挂 `backend.log`,
而宿主机跑 pytest 也会 import 它 ⇒ 测试里的 `mock_src` / `等待超过 0.0s` 会写进
容器正在写的 `data/logs/backend.log`（2026-12-01 实测该文件里混着 `D:\\DSH\\...`
宿主路径）。所以在 conftest 顶部就把 `TSP_LOG_DIR` 改道 —— 必须早于任何
`from app.main import ...`，fixture 来不及。
"""
from __future__ import annotations

import os
import tempfile

import pytest

#: 模块级执行：pytest 先导入 conftest，再收集测试模块，因此早于 app.main 的导入期钩子。
os.environ.setdefault(
    "TSP_LOG_DIR", tempfile.mkdtemp(prefix="tsp-test-logs-"),
)


@pytest.fixture(autouse=True)
def _isolate_stall_capture(tmp_path):
    from app import stall_capture

    stall_capture.configure(tmp_path / "stalls")
    yield
    stall_capture.configure(None)


@pytest.fixture(autouse=True)
def _isolate_pressure(tmp_path):
    """压力采样同样不许写进 `data/logs/`。

    这个仪表的价值全在「事故当时的原始序列」—— `pressure-YYYY-MM-DD.jsonl`
    里混进 pytest 桩点, 等于把证据本身弄脏 (与 stalls/ 同一个教训)。
    顺带清空环形缓冲与节流闸, 用例之间不会互相吞掉落盘。
    """
    from app.pressure import monitor as pressure

    pressure.configure(tmp_path / "pressure")
    pressure._samples.clear()
    pressure._last_written = None
    pressure._last_append_at = 0.0
    yield
    pressure.flush()
    pressure.configure(None)
