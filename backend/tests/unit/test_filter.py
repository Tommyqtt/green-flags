"""Unit tests for the heuristic pre-filter."""

import pytest
from avoidpit.agents.filter import _heuristic_filter


@pytest.mark.parametrize("content,expected", [
    ("这个签证代办机构太黑了，押金一分不退！", True),
    ("好", False),  # too short
    ("http://spam.com buy now http://spam2.com click here http://spam3.com", False),  # link dense
    ("😍😍😍😍😍😍😍😍😍😍买买买", False),  # emoji heavy
    ("申请的时候领区很重要，我在上海申请被拒了但北京的朋友顺利通过", True),
])
def test_heuristic_filter(content: str, expected: bool):
    assert _heuristic_filter(content) == expected
