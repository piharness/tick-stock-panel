"""天天基金 jbgk 费率解析：管理费 + 托管费，缺失不补 0。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analysis._fetch_etf_fees import parse_fee_html  # noqa: E402

SAMPLE = (
    "<table><tr><th>管理费率</th><td>0.15%（每年）</td>"
    "<th>托管费率</th><td>0.05%（每年）</td></tr></table>"
)


def test_total_fee_is_management_plus_custody() -> None:
    out = parse_fee_html(SAMPLE)
    assert out["management"] == 0.0015
    assert out["custody"] == 0.0005
    assert out["fee_rate"] == 0.002


def test_missing_fee_is_null_not_zero() -> None:
    out = parse_fee_html("<table><tr><th>管理费率</th><td>---</td></tr></table>")
    assert out == {"fee_rate": None, "management": None, "custody": None}
