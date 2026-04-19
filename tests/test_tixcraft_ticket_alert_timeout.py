import asyncio
import time

import pytest

from ticket_bot.config import AppConfig, BrowserConfig, EventConfig
from ticket_bot.platforms.tixcraft import TixcraftBot


class _DummyEngine:
    async def launch(self, **kwargs):
        return None

    async def new_page(self, url: str = ""):
        return None

    async def close(self):
        return None


class _AlertPage:
    async def evaluate(self, expression: str):
        if expression == "window.__ticketAlerts || []":
            return ["驗證碼不正確"]
        return None


class _HangingAlertPage:
    async def evaluate(self, expression: str):
        if expression == "window.__ticketAlerts || []":
            await asyncio.sleep(10.0)
        return None


def _make_bot(monkeypatch) -> TixcraftBot:
    monkeypatch.setattr("ticket_bot.platforms.tixcraft.create_engine", lambda _name: _DummyEngine())
    cfg = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="e", platform="tixcraft", url="https://tixcraft.com/activity/game/26_demo")],
    )
    return TixcraftBot(cfg, cfg.events[0])


@pytest.mark.asyncio
async def test_read_ticket_alerts_returns_alert_list(monkeypatch):
    bot = _make_bot(monkeypatch)
    bot.page = _AlertPage()

    alerts = await bot._read_ticket_alerts(timeout=0.2)

    assert alerts == ["驗證碼不正確"]


@pytest.mark.asyncio
async def test_read_ticket_alerts_times_out_instead_of_hanging(monkeypatch):
    bot = _make_bot(monkeypatch)
    bot.page = _HangingAlertPage()

    start = time.perf_counter()
    alerts = await bot._read_ticket_alerts(timeout=0.05)
    elapsed = time.perf_counter() - start

    assert alerts == []
    assert elapsed < 0.4
