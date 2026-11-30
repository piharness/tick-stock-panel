from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_settings_reads_server_and_auth_values_from_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for name in ("HOST", "PORT", "LOG_LEVEL", "AUTH_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text(
        "HOST=127.0.0.1\n"
        "PORT=4318\n"
        "LOG_LEVEL=DEBUG\n"
        "AUTH_PASSWORD=config-secret\n",
        encoding="utf-8",
    )

    configured = Settings(_env_file=env_path)

    assert configured.host == "127.0.0.1"
    assert configured.port == 4318
    assert configured.log_level == "DEBUG"
    assert configured.auth_password == "config-secret"


def test_watchdog_wedged_after_s_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """`watchdog_wedged_after_s` 是「真死锁 vs 管道争抢」的唯一判据, 不许取负。

    默认 300s 不是拍脑袋: 盘后每批冻结 50–75s, 300s 留了四倍裕度; 取 0 等于
    退回旧的「连续失败即杀」, 测试要能一眼看出这个值仍可配。
    """
    monkeypatch.delenv("WATCHDOG_WEDGED_AFTER_S", raising=False)

    assert Settings(_env_file=None).watchdog_wedged_after_s == 300.0
    assert Settings(_env_file=None, watchdog_wedged_after_s=0).watchdog_wedged_after_s == 0.0
    with pytest.raises(ValidationError):
        Settings(_env_file=None, watchdog_wedged_after_s=-1)

