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


class _OrderAlertPage:
    async def evaluate(self, expression: str):
        if expression == "window.__orderAlerts || []":
            return ["alert: 請選擇一種配送方式"]
        return None


class _HangingOrderAlertPage:
    async def evaluate(self, expression: str):
        if expression == "window.__orderAlerts || []":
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
async def test_read_order_alerts_returns_list(monkeypatch):
    bot = _make_bot(monkeypatch)
    bot.page = _OrderAlertPage()

    alerts = await bot._read_order_alerts(timeout=0.2)

    assert alerts == ["alert: 請選擇一種配送方式"]


@pytest.mark.asyncio
async def test_read_order_alerts_timeout_does_not_hang(monkeypatch):
    bot = _make_bot(monkeypatch)
    bot.page = _HangingOrderAlertPage()

    start = time.perf_counter()
    alerts = await bot._read_order_alerts(timeout=0.05)
    elapsed = time.perf_counter() - start

    assert alerts == []
    assert elapsed < 0.4


def test_classify_order_message_ignores_site_notice(monkeypatch):
    bot = _make_bot(monkeypatch)

    kind = bot._classify_order_message("請慎防詐騙，切勿相信來路不明的客服通知")

    assert kind == "notice"


def test_classify_order_message_detects_required_selection_error(monkeypatch):
    bot = _make_bot(monkeypatch)

    kind = bot._classify_order_message("請先選擇配送方式與付款方式")

    assert kind == "error"


def test_classify_order_message_detects_captcha_error(monkeypatch):
    bot = _make_bot(monkeypatch)

    kind = bot._classify_order_message("您所輸入的驗證碼不正確，請重新輸入")

    assert kind == "error"


def test_summarize_order_page_text_reports_sit_tight_without_nav_dump(monkeypatch):
    bot = _make_bot(monkeypatch)

    summary = bot._summarize_order_page_text(
        "TW 中文 國家 Taiwan United States 會員帳戶 請稍候，並避免進行任何操作..."
    )

    assert summary == "Sit tight / 請稍候"
