"""timer 模組測試"""

from datetime import datetime, timezone, timedelta
from unittest.mock import patch

import pytest

from ticket_bot.utils.timer import get_ntp_offset, countdown_activate


def test_ntp_offset_fallback():
    """所有 NTP 伺服器失敗 → 回傳 0"""
    with patch("ticket_bot.utils.timer.ntplib.NTPClient") as mock_cls:
        mock_cls.return_value.request.side_effect = Exception("timeout")
        offset = get_ntp_offset()
        assert offset == 0.0


@pytest.mark.asyncio
async def test_countdown_past_time():
    """開賣時間已過 → 立即執行"""
    called = False

    async def action():
        nonlocal called
        called = True

    past = datetime.now(timezone.utc) - timedelta(seconds=5)

    with patch("ticket_bot.utils.timer.get_ntp_offset", return_value=0.0):
        await countdown_activate(past, action)

    assert called is True


@pytest.mark.asyncio
async def test_countdown_near_future():
    """開賣時間在 0.5 秒後 → 等待後執行"""
    called = False

    async def action():
        nonlocal called
        called = True

    future = datetime.now(timezone.utc) + timedelta(seconds=0.5)

    with patch("ticket_bot.utils.timer.get_ntp_offset", return_value=0.0):
        await countdown_activate(future, action)

    assert called is True


@pytest.mark.asyncio
async def test_countdown_without_burst_runs_action_once():
    """完整搶票流程不可被 burst 重複觸發。"""
    calls = 0

    async def action():
        nonlocal calls
        calls += 1

    future = datetime.now(timezone.utc) + timedelta(milliseconds=10)

    with (
        patch("ticket_bot.utils.timer.get_ntp_offset", return_value=0.0),
        patch(
            "ticket_bot.utils.timer._burst_bandit.select",
            side_effect=AssertionError("burst=False 不應選擇 burst pattern"),
        ),
    ):
        try:
            await countdown_activate(future, action, latency_ms=10, burst=False)
        except TypeError as exc:
            pytest.fail(f"countdown_activate 應支援 burst=False: {exc}")

    assert calls == 1
