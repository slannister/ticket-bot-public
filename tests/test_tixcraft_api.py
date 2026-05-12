"""tixcraft_api cookie merge 測試"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import ticket_bot.platforms.tixcraft_api as tixcraft_api_module
from ticket_bot.config import AppConfig, BrowserConfig, EventConfig, ProxyConfig, SessionConfig
from ticket_bot.platforms.tixcraft_api import (
    DEFAULT_API_USER_AGENT,
    ORDER_BLOCKED_ERROR_CODE,
    SessionFailoverRequiredError,
    TixcraftApiBot,
)
from ticket_bot.platforms.tixcraft_parser import matches_any_keyword, split_match_keywords


ORDER_READY_HTML = """
<html>
  <body>
    <form id="checkout-form">
      <input type="hidden" name="_csrf" value="order-token" />
      <input type="radio" name="CheckoutForm[paymentId]" value="credit" checked />
      <input type="radio" name="CheckoutForm[shipmentId]" value="ibon" checked />
      <button type="submit" class="btn-primary">確認付款</button>
    </form>
  </body>
</html>
"""


@pytest.mark.asyncio
async def test_write_checkout_relay_records_full_mode_status_and_timing(tmp_path, monkeypatch):
    fake_module_file = tmp_path / "src" / "ticket_bot" / "platforms" / "tixcraft_api.py"
    fake_module_file.parent.mkdir(parents=True)
    fake_module_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(tixcraft_api_module, "__file__", str(fake_module_file))

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot._http = SimpleNamespace(cookies={"TIXUISID": "sid-from-api"})
    bot._selected_area_text = "2樓2B區"
    bot.last_submit_timing = {"entry_to_post_response_ms": 1234.56}

    await bot._write_checkout_relay(
        "https://tixcraft.com/ticket/order",
        mode="full",
        status="order_ready",
        final_url="https://tixcraft.com/ticket/checkout",
        reason="訂單付款/確認表單已出現",
    )

    relay_path = tmp_path / "checkout_relay.json"
    relay_data = json.loads(relay_path.read_text(encoding="utf-8"))

    assert relay_data["timestamp"].endswith("+08:00")
    assert relay_data["mode"] == "full"
    assert relay_data["status"] == "order_ready"
    assert relay_data["checkout_url"] == "https://tixcraft.com/ticket/order"
    assert relay_data["final_url"] == "https://tixcraft.com/ticket/checkout"
    assert relay_data["reason"] == "訂單付款/確認表單已出現"
    assert relay_data["event_name"] == "ITZY"
    assert relay_data["area"] == "2樓2B區"
    assert relay_data["timing"] == {"entry_to_post_response_ms": 1234.56}
    assert relay_data["cookies"] == [
        {"name": "TIXUISID", "value": "sid-from-api", "domain": ".tixcraft.com", "path": "/"}
    ]


def test_load_cookies_from_json_preserves_browser_values(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tixcraft_cookies.json").write_text(
        """[
  {"name": "__cflb", "value": "json-cflb"},
  {"name": "eps_sid", "value": "json-eps"},
  {"name": "_csrf", "value": ""}
]""",
        encoding="utf-8",
    )

    merged = TixcraftApiBot._load_cookies_from_json(
        {"__cflb": "browser-cflb", "BID": "browser-bid"},
        cookie_file=tmp_path / "tixcraft_cookies.json",
    )

    assert merged["__cflb"] == "browser-cflb"
    assert merged["BID"] == "browser-bid"
    assert "eps_sid" not in merged
    assert "_csrf" not in merged


@pytest.mark.asyncio
async def test_init_http_merges_exported_cookies_even_when_browser_cookie_count_is_high(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tixcraft_cookies.json").write_text(
        """[
  {"name": "__cflb", "value": "json-cflb"},
  {"name": "__cfwaitingroom", "value": "json-wr"}
]""",
        encoding="utf-8",
    )

    class FakePage:
        def __init__(self):
            self.synced = []

        async def get_all_cookies(self):
            return [{"name": f"cookie_{i}", "value": f"value_{i}"} for i in range(29)]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

        async def evaluate(self, expression):
            assert expression == "navigator.userAgent"
            return "Mozilla/5.0 Test"

    class FakeAsyncSession:
        def __init__(self, **kwargs):
            self.cookies = kwargs["cookies"]

        async def head(self, url, timeout=5):
            return SimpleNamespace(status_code=200)

    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.curl_requests.AsyncSession",
        FakeAsyncSession,
    )

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    event = config.events[0]
    bot = TixcraftApiBot(config, event)
    bot.page = FakePage()

    await bot._init_http()

    assert bot._http.cookies["__cflb"] == "json-cflb"
    assert bot._http.cookies["__cfwaitingroom"] == "json-wr"
    assert len(bot._http.cookies) == 31
    assert {cookie["name"] for cookie in bot.page.synced} == {"__cflb", "__cfwaitingroom"}


@pytest.mark.asyncio
async def test_init_http_skips_loading_sensitive_auth_cookie_from_json_fallback(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tixcraft_cookies.json").write_text(
        """[
  {"name": "TIXUISID", "value": "json-session"},
  {"name": "__cflb", "value": "json-cflb"}
]""",
        encoding="utf-8",
    )

    class FakePage:
        def __init__(self):
            self.synced = []

        async def get_all_cookies(self):
            return [{"name": "cf_clearance", "value": "browser-cf"}]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

        async def evaluate(self, expression):
            assert expression == "navigator.userAgent"
            return "Mozilla/5.0 Test"

    class FakeAsyncSession:
        def __init__(self, **kwargs):
            self.cookies = kwargs["cookies"]

    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.curl_requests.AsyncSession",
        FakeAsyncSession,
    )

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()

    await bot._init_http()

    assert "TIXUISID" not in bot._http.cookies
    assert bot._http.cookies["__cflb"] == "json-cflb"
    assert {cookie["name"] for cookie in bot.page.synced} == {"__cflb"}


@pytest.mark.asyncio
async def test_sync_cookies_to_browser_skips_sensitive_auth_cookies():
    class FakePage:
        def __init__(self):
            self.synced = []

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(
        cookies={
            "TIXUISID": "stale",
            "BID": "stale-bid",
            "eps_sid": "stale-eps",
            "_csrf": "csrf-new",
            "__cflb": "edge",
        }
    )

    await bot._sync_cookies_to_browser()

    assert {cookie["name"] for cookie in bot.page.synced} == {"__cflb"}


@pytest.mark.asyncio
async def test_sync_cookies_to_browser_can_include_sensitive_auth_cookies_for_handoff():
    class FakePage:
        def __init__(self):
            self.synced = []

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(
        cookies={
            "TIXUISID": "sid-from-api",
            "BID": "bid-from-api",
            "eps_sid": "eps-from-api",
            "_csrf": "csrf-from-api",
            "__cflb": "edge",
        }
    )

    await bot._sync_cookies_to_browser(include_auth=True)

    synced = {cookie["name"]: cookie["value"] for cookie in bot.page.synced}
    assert synced["TIXUISID"] == "sid-from-api"
    assert synced["BID"] == "bid-from-api"
    assert synced["eps_sid"] == "eps-from-api"
    assert synced["_csrf"] == "csrf-from-api"
    assert synced["__cflb"] == "edge"


@pytest.mark.asyncio
async def test_snapshot_and_restore_browser_auth_cookies():
    class FakePage:
        def __init__(self):
            self.synced = []

        async def get_all_cookies(self):
            return [
                {"name": "TIXUISID", "value": "sid-1"},
                {"name": "_csrf", "value": "csrf-1"},
                {"name": "__cflb", "value": "edge-1"},
            ]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()

    snapshot = await bot._snapshot_browser_auth_cookies()
    await bot._restore_browser_auth_cookies(snapshot)

    assert snapshot == {"TIXUISID": "sid-1", "_csrf": "csrf-1"}
    assert {cookie["name"] for cookie in bot.page.synced} == {"TIXUISID", "_csrf"}


@pytest.mark.asyncio
async def test_fill_ticket_form_api_syncs_api_auth_cookies_before_order_handoff(monkeypatch):
    class FakePage:
        def __init__(self):
            self.synced = []
            self.ops = []
            self.url = "https://tixcraft.com/ticket/ticket/demo"

        async def get_all_cookies(self):
            return [
                {"name": "TIXUISID", "value": "sid-before"},
                {"name": "BID", "value": "bid-before"},
                {"name": "_csrf", "value": "csrf-before"},
                {"name": "__cflb", "value": "edge-before"},
            ]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)
            self.ops.append(("set_cookies", list(cookies)))

        async def goto(self, url):
            self.url = url
            self.ops.append(("goto", url))

        async def sleep(self, _seconds):
            return None

        async def current_url(self):
            return self.url

        async def evaluate(self, expression):
            if expression == "document.documentElement.outerHTML":
                return ORDER_READY_HTML
            return None

    class FakeResp:
        def __init__(self, *, text="", status_code=200, headers=None, url="https://tixcraft.com/ticket/ticket/demo"):
            self.text = text
            self.status_code = status_code
            self.headers = headers or {}
            self.url = url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="checkout"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(
        cookies={
            "TIXUISID": "sid-from-api",
            "BID": "bid-from-api",
            "eps_sid": "eps-from-api",
            "_csrf": "csrf-from-api",
            "__cflb": "edge-from-api",
        }
    )

    ticket_html = """
    <form>
      <input type="hidden" name="_csrf" value="token-1" />
      <select name="TicketForm[ticketPrice][0]">
        <option value="0">0</option>
        <option value="1">1</option>
      </select>
    </form>
    """

    async def fake_api_get(_url, referer="", follow_redirects=False):
        return FakeResp(text=ticket_html, status_code=200, url="https://tixcraft.com/ticket/ticket/demo")

    async def fake_api_post(_url, _data, referer=""):
        return FakeResp(status_code=302, headers={"Location": "/ticket/order"})

    async def fake_solve_captcha(_referer_url):
        return "abcd"

    async def fake_handle_order():
        return None

    async def fake_write_checkout_relay(_checkout_url):
        return None

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(bot, "_api_post", fake_api_post)
    monkeypatch.setattr(bot, "_solve_captcha_api", fake_solve_captcha)
    monkeypatch.setattr(bot, "_handle_order", fake_handle_order)
    monkeypatch.setattr(bot, "_write_checkout_relay", fake_write_checkout_relay)

    ok = await bot._fill_ticket_form_api("https://tixcraft.com/ticket/ticket/demo")

    assert ok is True
    first_order_goto = next(
        idx for idx, op in enumerate(bot.page.ops)
        if op == ("goto", "https://tixcraft.com/ticket/order")
    )
    cookie_sets_before_order = [
        op[1] for op in bot.page.ops[:first_order_goto]
        if op[0] == "set_cookies"
    ]
    assert cookie_sets_before_order
    synced_before_order = {
        cookie["name"]: cookie["value"]
        for cookies in cookie_sets_before_order
        for cookie in cookies
    }
    assert synced_before_order["TIXUISID"] == "sid-from-api"
    assert synced_before_order["BID"] == "bid-from-api"
    assert synced_before_order["eps_sid"] == "eps-from-api"
    assert synced_before_order["_csrf"] == "csrf-from-api"


@pytest.mark.asyncio
async def test_fill_ticket_form_api_full_mode_stops_at_order_page_without_auto_checkout(monkeypatch):
    class FakePage:
        def __init__(self):
            self.synced = []
            self.ops = []
            self.url = "https://tixcraft.com/ticket/ticket/demo"

        async def get_all_cookies(self):
            return [{"name": "TIXUISID", "value": "sid-before"}]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)
            self.ops.append(("set_cookies", list(cookies)))

        async def goto(self, url):
            self.url = url
            self.ops.append(("goto", url))

        async def sleep(self, _seconds):
            return None

        async def current_url(self):
            return self.url

        async def evaluate(self, expression):
            if expression == "document.documentElement.outerHTML":
                return ORDER_READY_HTML
            return None

    class FakeResp:
        def __init__(self, *, text="", status_code=200, headers=None, url="https://tixcraft.com/ticket/ticket/demo"):
            self.text = text
            self.status_code = status_code
            self.headers = headers or {}
            self.url = url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(cookies={"TIXUISID": "sid-from-api"})

    ticket_html = """
    <form>
      <input type="hidden" name="_csrf" value="token-1" />
      <select name="TicketForm[ticketPrice][0]">
        <option value="0">0</option>
        <option value="1">1</option>
      </select>
    </form>
    """

    async def fake_api_get(_url, referer="", follow_redirects=False):
        return FakeResp(text=ticket_html, status_code=200, url="https://tixcraft.com/ticket/ticket/demo")

    async def fake_api_post(_url, _data, referer=""):
        return FakeResp(status_code=302, headers={"Location": "/ticket/order"})

    async def fake_solve_captcha(_referer_url):
        return "abcd"

    calls = {"handle_order": 0}

    async def fake_handle_order():
        calls["handle_order"] += 1

    relay_calls = []

    async def fake_write_checkout_relay(_checkout_url, **metadata):
        relay_calls.append((_checkout_url, metadata))

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(bot, "_api_post", fake_api_post)
    monkeypatch.setattr(bot, "_solve_captcha_api", fake_solve_captcha)
    monkeypatch.setattr(bot, "_handle_order", fake_handle_order)
    monkeypatch.setattr(bot, "_write_checkout_relay", fake_write_checkout_relay)

    ok = await bot._fill_ticket_form_api("https://tixcraft.com/ticket/ticket/demo")

    assert ok is True
    assert calls["handle_order"] == 0
    assert bot.page.url == "https://tixcraft.com/ticket/order"
    assert bot.last_error == ""
    assert relay_calls == [
        (
            "https://tixcraft.com/ticket/order",
            {
                "mode": "full",
                "status": "order_ready",
                "final_url": "https://tixcraft.com/ticket/order",
                "reason": "訂單付款/確認表單已出現",
            },
        )
    ]


@pytest.mark.asyncio
async def test_fill_ticket_form_api_full_mode_rejects_pending_order_page_timeout(monkeypatch):
    class FakePage:
        def __init__(self):
            self.synced = []
            self.url = "https://tixcraft.com/ticket/ticket/demo"

        async def get_all_cookies(self):
            return [{"name": "TIXUISID", "value": "sid-before"}]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

        async def goto(self, url):
            self.url = url

        async def sleep(self, _seconds):
            return None

        async def current_url(self):
            return self.url

        async def evaluate(self, expression):
            if expression == "document.documentElement.outerHTML":
                return "<html><body>請稍候，系統正在處理您的訂單...</body></html>"
            return None

    class FakeResp:
        def __init__(self, *, text="", status_code=200, headers=None, url="https://tixcraft.com/ticket/ticket/demo"):
            self.text = text
            self.status_code = status_code
            self.headers = headers or {}
            self.url = url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(cookies={"TIXUISID": "sid-from-api"})

    ticket_html = """
    <form>
      <input type="hidden" name="_csrf" value="token-1" />
      <select name="TicketForm[ticketPrice][0]">
        <option value="0">0</option>
        <option value="1">1</option>
      </select>
    </form>
    """

    async def fake_api_get(_url, referer="", follow_redirects=False):
        return FakeResp(text=ticket_html, status_code=200, url="https://tixcraft.com/ticket/ticket/demo")

    async def fake_api_post(_url, _data, referer=""):
        return FakeResp(status_code=302, headers={"Location": "/ticket/order"})

    async def fake_solve_captcha(_referer_url):
        return "abcd"

    async def forbidden_handle_order():
        raise AssertionError("full mode should not auto-checkout")

    relay_calls = []

    async def fake_write_checkout_relay(_checkout_url, **metadata):
        relay_calls.append((_checkout_url, metadata))

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(bot, "_api_post", fake_api_post)
    monkeypatch.setattr(bot, "_solve_captcha_api", fake_solve_captcha)
    monkeypatch.setattr(bot, "_handle_order", forbidden_handle_order)
    monkeypatch.setattr(bot, "_write_checkout_relay", fake_write_checkout_relay)

    ok = await bot._fill_ticket_form_api("https://tixcraft.com/ticket/ticket/demo")

    assert ok is False
    assert "訂單頁尚未確認成立" in bot.last_error
    assert "訂單頁仍在處理中" in bot.last_error
    assert relay_calls == [
        (
            "https://tixcraft.com/ticket/order",
            {
                "mode": "full",
                "status": "order_not_confirmed",
                "final_url": "https://tixcraft.com/ticket/order",
                "reason": "訂單頁仍在處理中",
            },
        )
    ]


@pytest.mark.asyncio
async def test_fill_ticket_form_api_full_mode_treats_purchase_limit_alert_as_existing_order(monkeypatch):
    class FakePage:
        def __init__(self):
            self.synced = []
            self.url = "https://tixcraft.com/ticket/ticket/demo"
            self._dialog_messages = []

        async def get_all_cookies(self):
            return [{"name": "TIXUISID", "value": "sid-before"}]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

        async def goto(self, url):
            if url.endswith("/ticket/order"):
                self._dialog_messages.append("已超過每場訂購張數限制 [#E0007]")
                self.url = "https://tixcraft.com/ticket/area/demo/1"
            else:
                self.url = url

        async def sleep(self, _seconds):
            return None

        async def current_url(self):
            return self.url

        async def evaluate(self, expression):
            if expression == "document.documentElement.outerHTML":
                return "<html><body>請稍候，系統正在處理您的訂單...</body></html>"
            return None

    class FakeResp:
        def __init__(self, *, text="", status_code=200, headers=None, url="https://tixcraft.com/ticket/ticket/demo"):
            self.text = text
            self.status_code = status_code
            self.headers = headers or {}
            self.url = url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(cookies={"TIXUISID": "sid-from-api"})

    ticket_html = """
    <form>
      <input type="hidden" name="_csrf" value="token-1" />
      <select name="TicketForm[ticketPrice][0]">
        <option value="0">0</option>
        <option value="1">1</option>
      </select>
    </form>
    """

    async def fake_api_get(_url, referer="", follow_redirects=False):
        return FakeResp(text=ticket_html, status_code=200, url="https://tixcraft.com/ticket/ticket/demo")

    async def fake_api_post(_url, _data, referer=""):
        return FakeResp(status_code=302, headers={"Location": "/ticket/order"})

    async def fake_solve_captcha(_referer_url):
        return "abcd"

    async def forbidden_handle_order():
        raise AssertionError("full mode should not auto-checkout")

    relay_calls = []

    async def fake_write_checkout_relay(_checkout_url, **metadata):
        relay_calls.append((_checkout_url, metadata))

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(bot, "_api_post", fake_api_post)
    monkeypatch.setattr(bot, "_solve_captcha_api", fake_solve_captcha)
    monkeypatch.setattr(bot, "_handle_order", forbidden_handle_order)
    monkeypatch.setattr(bot, "_write_checkout_relay", fake_write_checkout_relay)

    ok = await bot._fill_ticket_form_api("https://tixcraft.com/ticket/ticket/demo")

    assert ok is True
    assert bot.last_error == ""
    assert relay_calls == [
        (
            "https://tixcraft.com/ticket/order",
            {
                "mode": "full",
                "status": "existing_order",
                "final_url": "https://tixcraft.com/ticket/order",
                "reason": "已達每場訂購張數限制，帳號可能已有待付款訂單；請到會員訂單確認",
            },
        )
    ]


@pytest.mark.asyncio
async def test_fill_ticket_form_api_full_mode_rejects_insufficient_seats_alert(monkeypatch):
    class FakePage:
        def __init__(self):
            self.synced = []
            self.url = "https://tixcraft.com/ticket/ticket/demo"
            self._dialog_messages = []

        async def get_all_cookies(self):
            return [{"name": "TIXUISID", "value": "sid-before"}]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

        async def goto(self, url):
            if url.endswith("/ticket/order"):
                self._dialog_messages.append("您的選購條件已無足夠連續座位 [#E0016]")
                self.url = "https://tixcraft.com/ticket/area/demo/1"
            else:
                self.url = url

        async def sleep(self, _seconds):
            return None

        async def current_url(self):
            return self.url

        async def evaluate(self, expression):
            if expression == "document.documentElement.outerHTML":
                return "<html><body>請稍候，系統正在處理您的訂單...</body></html>"
            return None

    class FakeResp:
        def __init__(self, *, text="", status_code=200, headers=None, url="https://tixcraft.com/ticket/ticket/demo"):
            self.text = text
            self.status_code = status_code
            self.headers = headers or {}
            self.url = url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(cookies={"TIXUISID": "sid-from-api"})

    ticket_html = """
    <form>
      <input type="hidden" name="_csrf" value="token-1" />
      <select name="TicketForm[ticketPrice][0]">
        <option value="0">0</option>
        <option value="1">1</option>
      </select>
    </form>
    """

    async def fake_api_get(_url, referer="", follow_redirects=False):
        return FakeResp(text=ticket_html, status_code=200, url="https://tixcraft.com/ticket/ticket/demo")

    async def fake_api_post(_url, _data, referer=""):
        return FakeResp(status_code=302, headers={"Location": "/ticket/order"})

    async def fake_solve_captcha(_referer_url):
        return "abcd"

    async def forbidden_handle_order():
        raise AssertionError("full mode should not auto-checkout")

    async def fake_write_checkout_relay(_checkout_url, **_metadata):
        return None

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(bot, "_api_post", fake_api_post)
    monkeypatch.setattr(bot, "_solve_captcha_api", fake_solve_captcha)
    monkeypatch.setattr(bot, "_handle_order", forbidden_handle_order)
    monkeypatch.setattr(bot, "_write_checkout_relay", fake_write_checkout_relay)

    ok = await bot._fill_ticket_form_api("https://tixcraft.com/ticket/ticket/demo")

    assert ok is False
    assert "無足夠連續座位" in bot.last_error


@pytest.mark.asyncio
async def test_fill_ticket_form_api_full_mode_treats_order_blocked_after_redirect_as_submitted(monkeypatch):
    class FakePage:
        def __init__(self):
            self.synced = []
            self.url = "https://tixcraft.com/ticket/ticket/demo"

        async def get_all_cookies(self):
            return [{"name": "TIXUISID", "value": "sid-before"}]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

        async def goto(self, url):
            self.url = url

        async def sleep(self, _seconds):
            return None

        async def current_url(self):
            return self.url

        async def evaluate(self, expression):
            if expression == "document.documentElement.outerHTML":
                return (
                    "<h1>Your Browsing Activity Has Been Paused</h1>"
                    "<p>We've detected unusual behavior on either your network or your browser.</p>"
                )
            return None

    class FakeResp:
        def __init__(self, *, text="", status_code=200, headers=None, url="https://tixcraft.com/ticket/ticket/demo"):
            self.text = text
            self.status_code = status_code
            self.headers = headers or {}
            self.url = url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(cookies={"TIXUISID": "sid-from-api"})

    ticket_html = """
    <form>
      <input type="hidden" name="_csrf" value="token-1" />
      <select name="TicketForm[ticketPrice][0]">
        <option value="0">0</option>
        <option value="1">1</option>
      </select>
    </form>
    """

    async def fake_api_get(_url, referer="", follow_redirects=False):
        return FakeResp(text=ticket_html, status_code=200, url="https://tixcraft.com/ticket/ticket/demo")

    async def fake_api_post(_url, _data, referer=""):
        return FakeResp(status_code=302, headers={"Location": "/ticket/order"})

    async def fake_solve_captcha(_referer_url):
        return "abcd"

    async def forbidden_handle_order():
        raise AssertionError("full mode should not auto-checkout")

    async def fake_write_checkout_relay(_checkout_url, **_metadata):
        return None

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(bot, "_api_post", fake_api_post)
    monkeypatch.setattr(bot, "_solve_captcha_api", fake_solve_captcha)
    monkeypatch.setattr(bot, "_handle_order", forbidden_handle_order)
    monkeypatch.setattr(bot, "_write_checkout_relay", fake_write_checkout_relay)

    ok = await bot._fill_ticket_form_api("https://tixcraft.com/ticket/ticket/demo")

    assert ok is True
    assert bot.last_error == ""


@pytest.mark.asyncio
async def test_fill_ticket_form_api_full_mode_reports_login_redirect_after_order_handoff(monkeypatch):
    class FakePage:
        def __init__(self):
            self.synced = []
            self.url = "https://tixcraft.com/ticket/ticket/demo"

        async def get_all_cookies(self):
            return [{"name": "TIXUISID", "value": "sid-before"}]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

        async def goto(self, url):
            # 模擬 order 載入後立刻被導去登入頁（session 失效）
            if url.endswith("/ticket/order"):
                self.url = "https://tixcraft.com/login"
            else:
                self.url = url

        async def sleep(self, _seconds):
            return None

        async def current_url(self):
            return self.url

        async def evaluate(self, expression):
            if expression == "document.documentElement.outerHTML":
                return "<html><body>login required</body></html>"
            return None

    class FakeResp:
        def __init__(self, *, text="", status_code=200, headers=None, url="https://tixcraft.com/ticket/ticket/demo"):
            self.text = text
            self.status_code = status_code
            self.headers = headers or {}
            self.url = url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(cookies={"TIXUISID": "sid-from-api"})

    ticket_html = """
    <form>
      <input type="hidden" name="_csrf" value="token-1" />
      <select name="TicketForm[ticketPrice][0]">
        <option value="0">0</option>
        <option value="1">1</option>
      </select>
    </form>
    """

    async def fake_api_get(_url, referer="", follow_redirects=False):
        return FakeResp(text=ticket_html, status_code=200, url="https://tixcraft.com/ticket/ticket/demo")

    async def fake_api_post(_url, _data, referer=""):
        return FakeResp(status_code=302, headers={"Location": "/ticket/order"})

    async def fake_solve_captcha(_referer_url):
        return "abcd"

    calls = {"handle_order": 0}

    async def fake_handle_order():
        calls["handle_order"] += 1

    async def fake_write_checkout_relay(_checkout_url, **_metadata):
        return None

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(bot, "_api_post", fake_api_post)
    monkeypatch.setattr(bot, "_solve_captcha_api", fake_solve_captcha)
    monkeypatch.setattr(bot, "_handle_order", fake_handle_order)
    monkeypatch.setattr(bot, "_write_checkout_relay", fake_write_checkout_relay)

    ok = await bot._fill_ticket_form_api("https://tixcraft.com/ticket/ticket/demo")

    assert ok is False
    assert "被導到登入頁" in bot.last_error
    assert calls["handle_order"] == 0


@pytest.mark.asyncio
async def test_fill_ticket_form_api_skips_sold_out_ticket_price_select(monkeypatch):
    class FakePage:
        def __init__(self):
            self.url = "https://tixcraft.com/ticket/ticket/26_diivtp/22391/2/86"

        async def get_all_cookies(self):
            return [{"name": "TIXUISID", "value": "sid-before"}]

        async def set_cookies(self, _cookies):
            return None

        async def goto(self, url):
            self.url = url

        async def current_url(self):
            return self.url

        async def evaluate(self, expression):
            if expression == "document.documentElement.outerHTML":
                return ORDER_READY_HTML
            return None

    class FakeResp:
        def __init__(self, *, text="", status_code=200, headers=None, url="https://tixcraft.com/ticket/ticket/26_diivtp/22391/2/86"):
            self.text = text
            self.status_code = status_code
            self.headers = headers or {}
            self.url = url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="DIIV", platform="tixcraft", url="https://tixcraft.com/activity/game/26_diivtp", ticket_count=1)],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(cookies={"TIXUISID": "sid-from-api"})

    ticket_html = """
    <form id="form-ticket-ticket">
      <input type="hidden" name="_csrf" value="token-1" />
      <select id="TicketForm_ticketPrice_03" class="form-select mobile-select" name="TicketForm[ticketPrice][03]">
        <option value="選購一空" selected disabled>選購一空</option>
      </select>
      <select id="TicketForm_ticketPrice_04" class="form-select mobile-select" name="TicketForm[ticketPrice][04]">
        <option value="0">0</option>
        <option value="1">1</option>
        <option value="2">2</option>
        <option value="3">3</option>
        <option value="4">4</option>
      </select>
    </form>
    """
    posted = {}

    async def fake_api_get(_url, referer="", follow_redirects=False):
        return FakeResp(text=ticket_html)

    async def fake_api_post(_url, data, referer=""):
        posted.update(data)
        return FakeResp(status_code=302, headers={"Location": "/ticket/order"})

    async def fake_solve_captcha(_referer_url):
        return "abcd"

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(bot, "_api_post", fake_api_post)
    monkeypatch.setattr(bot, "_solve_captcha_api", fake_solve_captcha)

    ok = await bot._fill_ticket_form_api("https://tixcraft.com/ticket/ticket/26_diivtp/22391/2/86")

    assert ok is True
    assert posted["TicketForm[ticketPrice][04]"] == "1"
    assert "TicketForm[ticketPrice][03]" not in posted


@pytest.mark.asyncio
async def test_fill_ticket_form_api_uses_browser_session_when_api_ticket_page_is_logged_out(monkeypatch):
    class FakePage:
        async def current_url(self):
            return "https://tixcraft.com/activity/game/26_demo"

    class FakeResp:
        def __init__(self, *, text="", status_code=200, headers=None, url="https://tixcraft.com/ticket/ticket/demo"):
            self.text = text
            self.status_code = status_code
            self.headers = headers or {}
            self.url = url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="Demo", platform="tixcraft", url="https://tixcraft.com/activity/game/26_demo")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(cookies={})

    ticket_html = """
    <nav><a href="/login">會員登入</a></nav>
    <form>
      <input type="hidden" name="_csrf" value="token-1" />
      <select name="TicketForm[ticketPrice][0]">
        <option value="0">0</option>
        <option value="1">1</option>
      </select>
    </form>
    """

    called = {"browser_session": 0}

    async def fake_api_get(_url, referer="", follow_redirects=False):
        return FakeResp(text=ticket_html)

    async def forbidden_solve_captcha(_referer_url):
        raise AssertionError("captcha should use browser session, not logged-out API session")

    async def forbidden_api_post(_url, _data, referer=""):
        raise AssertionError("should not submit with logged-out API session")

    async def fake_browser_session_submit(url):
        called["browser_session"] += 1
        assert url == "https://tixcraft.com/ticket/ticket/demo"
        return True

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(bot, "_solve_captcha_api", forbidden_solve_captcha)
    monkeypatch.setattr(bot, "_api_post", forbidden_api_post)
    monkeypatch.setattr(bot, "_fill_ticket_form_with_browser_session", fake_browser_session_submit, raising=False)

    ok = await bot._fill_ticket_form_api("https://tixcraft.com/ticket/ticket/demo")

    assert ok is True
    assert called["browser_session"] == 1


@pytest.mark.asyncio
async def test_fill_ticket_form_with_browser_session_navigates_and_uses_base_browser_flow(monkeypatch):
    class FakePage:
        def __init__(self):
            self.url = "https://tixcraft.com/activity/game/26_demo"
            self.gotos = []

        async def goto(self, url):
            self.gotos.append(url)
            self.url = url

        async def sleep(self, _seconds):
            return None

        async def current_url(self):
            return self.url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="Demo", platform="tixcraft", url="https://tixcraft.com/activity/game/26_demo")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    called = {"base_fill": 0}

    async def fake_is_login_required(_url: str = ""):
        return False

    async def fake_base_fill(self):
        called["base_fill"] += 1
        self.page.url = "https://tixcraft.com/ticket/order"

    monkeypatch.setattr(bot, "_is_login_required", fake_is_login_required)
    monkeypatch.setattr("ticket_bot.platforms.tixcraft.TixcraftBot._fill_ticket_form", fake_base_fill)

    ok = await bot._fill_ticket_form_with_browser_session("https://tixcraft.com/ticket/ticket/demo")

    assert ok is True
    assert bot.page.gotos == ["https://tixcraft.com/ticket/ticket/demo"]
    assert called["base_fill"] == 1


@pytest.mark.asyncio
async def test_fill_ticket_form_with_browser_session_relabels_ticket_page_return_as_submit_failure(monkeypatch):
    class FakePage:
        def __init__(self):
            self.url = "https://tixcraft.com/activity/game/26_demo"

        async def goto(self, url):
            self.url = url

        async def sleep(self, _seconds):
            return None

        async def current_url(self):
            return self.url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="Demo", platform="tixcraft", url="https://tixcraft.com/activity/game/26_demo")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot.last_error = "步驟3：API session 未登入，需要改用瀏覽器 session"

    async def fake_is_login_required(_url: str = ""):
        return False

    async def fake_base_fill(self):
        self.page.url = "https://tixcraft.com/ticket/ticket/demo"

    monkeypatch.setattr(bot, "_is_login_required", fake_is_login_required)
    monkeypatch.setattr("ticket_bot.platforms.tixcraft.TixcraftBot._fill_ticket_form", fake_base_fill)

    ok = await bot._fill_ticket_form_with_browser_session("https://tixcraft.com/ticket/ticket/demo")

    assert ok is False
    assert "登入" not in bot.last_error
    assert "驗證碼" in bot.last_error


@pytest.mark.asyncio
async def test_fill_ticket_form_api_restores_auth_snapshot_when_redirected_to_login(monkeypatch):
    class FakePage:
        def __init__(self):
            self.synced = []
            self.url = "https://tixcraft.com/ticket/order"

        async def get_all_cookies(self):
            return [
                {"name": "TIXUISID", "value": "sid-before"},
                {"name": "_csrf", "value": "csrf-before"},
                {"name": "__cflb", "value": "edge-before"},
            ]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

        async def goto(self, url):
            self.url = url

        async def sleep(self, _seconds):
            return None

        async def current_url(self):
            return self.url

    class FakeResp:
        def __init__(self, *, text="", status_code=200, headers=None, url="https://tixcraft.com/ticket/ticket/demo"):
            self.text = text
            self.status_code = status_code
            self.headers = headers or {}
            self.url = url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="checkout"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(cookies={"__cflb": "edge-from-api"})

    ticket_html = """
    <form>
      <input type="hidden" name="_csrf" value="token-1" />
      <select name="TicketForm[ticketPrice][0]">
        <option value="0">0</option>
        <option value="1">1</option>
      </select>
    </form>
    """

    async def fake_api_get(_url, referer="", follow_redirects=False):
        return FakeResp(text=ticket_html, status_code=200, url="https://tixcraft.com/ticket/ticket/demo")

    async def fake_api_post(_url, _data, referer=""):
        return FakeResp(status_code=302, headers={"Location": "/ticket/order"})

    async def fake_solve_captcha(_referer_url):
        return "abcd"

    async def fake_handle_order():
        bot.page.url = "https://tixcraft.com/login"

    async def fake_write_checkout_relay(_checkout_url):
        return None

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(bot, "_api_post", fake_api_post)
    monkeypatch.setattr(bot, "_solve_captcha_api", fake_solve_captcha)
    monkeypatch.setattr(bot, "_handle_order", fake_handle_order)
    monkeypatch.setattr(bot, "_write_checkout_relay", fake_write_checkout_relay)

    ok = await bot._fill_ticket_form_api("https://tixcraft.com/ticket/ticket/demo")

    assert ok is False
    assert "被導到登入頁" in bot.last_error
    synced_names = [cookie["name"] for cookie in bot.page.synced]
    assert "__cflb" in synced_names
    assert "TIXUISID" in synced_names
    assert "_csrf" in synced_names


@pytest.mark.asyncio
async def test_fill_ticket_form_api_marks_order_blocked_403_and_stops_before_handle_order(monkeypatch):
    class FakePage:
        def __init__(self):
            self.synced = []
            self.url = "https://tixcraft.com/ticket/order"

        async def get_all_cookies(self):
            return [
                {"name": "TIXUISID", "value": "sid-before"},
                {"name": "_csrf", "value": "csrf-before"},
                {"name": "__cflb", "value": "edge-before"},
            ]

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

        async def goto(self, url):
            self.url = url

        async def sleep(self, _seconds):
            return None

        async def current_url(self):
            return self.url

        async def evaluate(self, expression):
            if expression == "document.documentElement.outerHTML":
                return (
                    "<h1>Your Browsing Activity Has Been Paused</h1>"
                    "<p>We've detected unusual behavior on either your network or your browser.</p>"
                )
            return None

    class FakeResp:
        def __init__(self, *, text="", status_code=200, headers=None, url="https://tixcraft.com/ticket/ticket/demo"):
            self.text = text
            self.status_code = status_code
            self.headers = headers or {}
            self.url = url

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="checkout"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = SimpleNamespace(cookies={"__cflb": "edge-from-api"})

    ticket_html = """
    <form>
      <input type="hidden" name="_csrf" value="token-1" />
      <select name="TicketForm[ticketPrice][0]">
        <option value="0">0</option>
        <option value="1">1</option>
      </select>
    </form>
    """

    calls = {"handle_order": 0}

    async def fake_api_get(_url, referer="", follow_redirects=False):
        return FakeResp(text=ticket_html, status_code=200, url="https://tixcraft.com/ticket/ticket/demo")

    async def fake_api_post(_url, _data, referer=""):
        return FakeResp(status_code=302, headers={"Location": "/ticket/order"})

    async def fake_solve_captcha(_referer_url):
        return "abcd"

    async def fake_handle_order():
        calls["handle_order"] += 1

    async def fake_write_checkout_relay(_checkout_url):
        return None

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(bot, "_api_post", fake_api_post)
    monkeypatch.setattr(bot, "_solve_captcha_api", fake_solve_captcha)
    monkeypatch.setattr(bot, "_handle_order", fake_handle_order)
    monkeypatch.setattr(bot, "_write_checkout_relay", fake_write_checkout_relay)

    ok = await bot._fill_ticket_form_api("https://tixcraft.com/ticket/ticket/demo")

    assert ok is False
    assert bot.last_error.startswith(f"{ORDER_BLOCKED_ERROR_CODE}:")
    assert calls["handle_order"] == 0
    synced_names = [cookie["name"] for cookie in bot.page.synced]
    assert "__cflb" in synced_names
    assert "TIXUISID" in synced_names
    assert "_csrf" in synced_names


@pytest.mark.asyncio
async def test_close_restores_auth_cookie_baseline_when_current_page_requires_login():
    class FakePage:
        def __init__(self):
            self.synced = []
            self.url = "https://tixcraft.com/login"

        async def set_cookies(self, cookies):
            self.synced.extend(cookies)

        async def current_url(self):
            return self.url

        async def evaluate(self, expression):
            if expression == "document.documentElement.outerHTML":
                return '<nav><a href="/login">會員登入</a></nav>'
            return None

    class FakeHttp:
        def __init__(self):
            self.closed = False

        async def close(self):
            self.closed = True

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="checkout"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    bot._http = FakeHttp()
    bot._auth_cookie_baseline = {"TIXUISID": "sid-base", "_csrf": "csrf-base"}

    await bot.close()

    assert bot._http is None
    assert {cookie["name"] for cookie in bot.page.synced} == {"TIXUISID", "_csrf"}


@pytest.mark.asyncio
async def test_fill_ticket_form_revalidates_login_on_api_login_error(monkeypatch):
    class FakePage:
        async def current_url(self):
            return "https://tixcraft.com/ticket/ticket/26_itzy/1/1"

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="checkout"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()

    called = {"gate": 0, "fallback": 0}

    async def fake_fill_ticket_form_api(_url: str):
        bot.last_error = "步驟4 Sit tight：被導到登入頁 (https://tixcraft.com/login)"
        return False

    async def fake_ensure_login_gate(timeout: float = 120.0):
        called["gate"] += 1

    async def forbidden_fallback(*_args, **_kwargs):
        called["fallback"] += 1
        raise AssertionError("should not fallback to browser ticket form on login error")

    monkeypatch.setattr(bot, "_fill_ticket_form_api", fake_fill_ticket_form_api)
    monkeypatch.setattr(bot, "ensure_login_gate", fake_ensure_login_gate)
    monkeypatch.setattr("ticket_bot.platforms.tixcraft.TixcraftBot._fill_ticket_form", forbidden_fallback)

    await bot._fill_ticket_form()

    assert called["gate"] == 1
    assert called["fallback"] == 0


@pytest.mark.asyncio
async def test_api_loop_revalidates_login_and_rebuilds_session_on_login_error(monkeypatch):
    class FakePage:
        async def sleep(self, _seconds):
            raise AssertionError("should rebuild login before sleeping for a blind retry")

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="Demo", platform="tixcraft", url="https://tixcraft.com/ticket/ticket/demo")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()

    called = {"gate": 0, "wait": 0, "init": 0}

    async def fake_ensure_session():
        return None

    async def fake_fill_ticket_form_api(_ticket_url):
        bot.last_error = "步驟3：cookie 過期，需要重新登入"
        return False

    async def fake_ensure_login_gate(timeout: float = 120.0):
        called["gate"] += 1

    async def fake_wait_for_browser_session_ready(timeout: float = 20.0):
        called["wait"] += 1

    async def fake_init_http():
        called["init"] += 1
        raise RuntimeError("stop-after-session-rebuild")

    monkeypatch.setattr(bot, "_ensure_session", fake_ensure_session)
    monkeypatch.setattr(bot, "_fill_ticket_form_api", fake_fill_ticket_form_api)
    monkeypatch.setattr(bot, "ensure_login_gate", fake_ensure_login_gate)
    monkeypatch.setattr(bot, "_wait_for_browser_session_ready", fake_wait_for_browser_session_ready)
    monkeypatch.setattr(bot, "_init_http", fake_init_http)

    with pytest.raises(RuntimeError, match="stop-after-session-rebuild"):
        await bot._api_loop()

    assert called == {"gate": 1, "wait": 1, "init": 1}


@pytest.mark.asyncio
async def test_full_run_uses_ensure_login_gate(monkeypatch):
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full", pre_warm=False),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])

    called = {"gate": 0}

    async def fake_start_browser():
        return None

    async def fake_open_page(_url: str):
        return None

    async def fake_is_login_required(_url: str = ""):
        return False

    async def fake_ensure_login_gate(timeout: float = 120.0):
        called["gate"] += 1

    async def fake_wait_for_browser_session_ready(timeout: float = 20.0):
        return None

    async def fake_init_http():
        return None

    async def fake_api_loop():
        return True

    monkeypatch.setattr(bot, "start_browser", fake_start_browser)
    monkeypatch.setattr(bot, "_open_page", fake_open_page)
    monkeypatch.setattr(bot, "_is_login_required", fake_is_login_required)
    monkeypatch.setattr(bot, "ensure_login_gate", fake_ensure_login_gate)
    monkeypatch.setattr(bot, "_wait_for_browser_session_ready", fake_wait_for_browser_session_ready)
    monkeypatch.setattr(bot, "_init_http", fake_init_http)
    monkeypatch.setattr(bot, "_api_loop", fake_api_loop)

    ok = await bot.run()

    assert ok is True
    assert called["gate"] == 1


@pytest.mark.asyncio
async def test_full_run_reuses_prewarmed_browser(monkeypatch):
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full", pre_warm=True),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = object()

    called = {"start": 0, "prewarm": 0, "open": 0, "gate": 0}

    async def fake_start_browser():
        called["start"] += 1

    async def fake_pre_warm():
        called["prewarm"] += 1

    async def fake_open_page(_url: str):
        called["open"] += 1

    async def fake_is_login_required(_url: str = ""):
        return False

    async def fake_ensure_login_gate(timeout: float = 120.0):
        called["gate"] += 1

    async def fake_wait_for_browser_session_ready(timeout: float = 20.0):
        return None

    async def fake_init_http():
        return None

    async def fake_api_loop():
        return True

    monkeypatch.setattr(bot, "start_browser", fake_start_browser)
    monkeypatch.setattr(bot, "pre_warm", fake_pre_warm)
    monkeypatch.setattr(bot, "_open_page", fake_open_page)
    monkeypatch.setattr(bot, "_is_login_required", fake_is_login_required)
    monkeypatch.setattr(bot, "ensure_login_gate", fake_ensure_login_gate)
    monkeypatch.setattr(bot, "_wait_for_browser_session_ready", fake_wait_for_browser_session_ready)
    monkeypatch.setattr(bot, "_init_http", fake_init_http)
    monkeypatch.setattr(bot, "_api_loop", fake_api_loop)

    ok = await bot.run()

    assert ok is True
    assert called == {"start": 0, "prewarm": 0, "open": 0, "gate": 1}


@pytest.mark.asyncio
async def test_api_loop_stops_retry_when_order_blocked_403(monkeypatch):
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/ticket/ticket/demo/1/1")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    attempts = {"fill": 0}

    async def fake_ensure_session():
        return None

    async def fake_fill(_ticket_url: str):
        attempts["fill"] += 1
        bot.last_error = (
            f"{ORDER_BLOCKED_ERROR_CODE}: 步驟4 Sit tight："
            "POST 301 後首個 order 載入 命中 Browsing Activity 封鎖頁 "
            "(https://tixcraft.com/ticket/order)"
        )
        return False

    monkeypatch.setattr(bot, "_ensure_session", fake_ensure_session)
    monkeypatch.setattr(bot, "_fill_ticket_form_api", fake_fill)

    ok = await bot._api_loop()

    assert ok is False
    assert attempts["fill"] == 1


@pytest.mark.asyncio
async def test_full_watch_uses_ensure_login_gate(monkeypatch):
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver", api_mode="full", pre_warm=False),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])

    called = {"gate": 0}

    async def fake_start_browser():
        return None

    async def fake_is_login_required(_url: str = ""):
        return False

    async def fake_ensure_login_gate(timeout: float = 120.0):
        called["gate"] += 1
        raise RuntimeError("stop-after-gate")

    monkeypatch.setattr(bot, "start_browser", fake_start_browser)
    monkeypatch.setattr(bot, "_is_login_required", fake_is_login_required)
    monkeypatch.setattr(bot, "ensure_login_gate", fake_ensure_login_gate)

    with pytest.raises(RuntimeError, match="stop-after-gate"):
        await bot.watch(interval=0.5)

    assert called["gate"] == 1


@pytest.mark.asyncio
async def test_init_http_passes_proxy_to_api_session(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tixcraft_cookies.json").write_text("[]", encoding="utf-8")

    class FakePage:
        async def get_all_cookies(self):
            return [{"name": "BID", "value": "browser-bid"}]

        async def set_cookies(self, cookies):
            raise AssertionError(f"unexpected cookie sync: {cookies}")

        async def evaluate(self, expression):
            assert expression == "navigator.userAgent"
            return "Mozilla/5.0 Test"

    class FakeAsyncSession:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.cookies = kwargs["cookies"]

        async def head(self, url, timeout=5):
            return SimpleNamespace(status_code=200)

    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.curl_requests.AsyncSession",
        FakeAsyncSession,
    )

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        proxy=ProxyConfig(enabled=True, rotate=False, servers=["http://proxy.example:3128"]),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    event = config.events[0]
    bot = TixcraftApiBot(config, event)
    bot.page = FakePage()

    await bot._init_http()

    assert bot._proxy_server == "http://proxy.example:3128"
    assert bot._http.kwargs["proxy"] == "http://proxy.example:3128"


@pytest.mark.asyncio
async def test_init_http_uses_session_cookie_file_when_provided(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "cookies_a.json").write_text(
        """[
  {"name": "eps_sid", "value": "json-eps"},
  {"name": "__cflb", "value": "json-cflb"}
]""",
        encoding="utf-8",
    )

    class FakePage:
        async def get_all_cookies(self):
            return [{"name": "BID", "value": "browser-bid"}]

        async def set_cookies(self, cookies):
            return None

        async def evaluate(self, expression):
            assert expression == "navigator.userAgent"
            return "Mozilla/5.0 Test"

    class FakeAsyncSession:
        def __init__(self, **kwargs):
            self.cookies = kwargs["cookies"]

    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.curl_requests.AsyncSession",
        FakeAsyncSession,
    )

    sessions = [
        SessionConfig(name="帳號A", user_data_dir="./profile_a", cookie_file="./cookies_a.json"),
        SessionConfig(name="帳號B", user_data_dir="./profile_b"),
    ]
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        sessions=sessions,
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0], session=sessions[0])
    bot.page = FakePage()

    await bot._init_http()

    assert "eps_sid" not in bot._http.cookies
    assert bot._http.cookies["__cflb"] == "json-cflb"


@pytest.mark.asyncio
async def test_init_http_skips_global_cookie_file_for_multi_session_without_cookie_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tixcraft_cookies.json").write_text(
        """[
  {"name": "eps_sid", "value": "json-eps"}
]""",
        encoding="utf-8",
    )

    class FakePage:
        async def get_all_cookies(self):
            return [{"name": "BID", "value": "browser-bid"}]

        async def set_cookies(self, cookies):
            return None

        async def evaluate(self, expression):
            assert expression == "navigator.userAgent"
            return "Mozilla/5.0 Test"

    class FakeAsyncSession:
        def __init__(self, **kwargs):
            self.cookies = kwargs["cookies"]

    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.curl_requests.AsyncSession",
        FakeAsyncSession,
    )

    sessions = [
        SessionConfig(name="帳號A", user_data_dir="./profile_a"),
        SessionConfig(name="帳號B", user_data_dir="./profile_b"),
    ]
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        sessions=sessions,
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0], session=sessions[0])
    bot.page = FakePage()

    await bot._init_http()

    assert "eps_sid" not in bot._http.cookies


@pytest.mark.asyncio
async def test_init_http_closes_existing_client_before_replacing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tixcraft_cookies.json").write_text("[]", encoding="utf-8")

    class FakePage:
        async def get_all_cookies(self):
            return [{"name": "BID", "value": "browser-bid"}]

        async def set_cookies(self, cookies):
            return None

        async def evaluate(self, expression):
            assert expression == "navigator.userAgent"
            return "Mozilla/5.0 Test"

    class ExistingClient:
        def __init__(self):
            self.closed = False

        async def aclose(self):
            self.closed = True

    class FakeAsyncSession:
        def __init__(self, **kwargs):
            self.cookies = kwargs["cookies"]

        async def head(self, url, timeout=5):
            return SimpleNamespace(status_code=200)

    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.curl_requests.AsyncSession",
        FakeAsyncSession,
    )

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    old_client = ExistingClient()
    bot._http = old_client

    await bot._init_http()

    assert old_client.closed is True
    assert isinstance(bot._http, FakeAsyncSession)


@pytest.mark.asyncio
async def test_init_http_awaits_async_close_when_close_returns_coroutine(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tixcraft_cookies.json").write_text("[]", encoding="utf-8")

    class FakePage:
        async def get_all_cookies(self):
            return [{"name": "BID", "value": "browser-bid"}]

        async def set_cookies(self, cookies):
            return None

        async def evaluate(self, expression):
            assert expression == "navigator.userAgent"
            return "Mozilla/5.0 Test"

    class ExistingClient:
        def __init__(self):
            self.closed = False

        async def close(self):
            self.closed = True

    class FakeAsyncSession:
        def __init__(self, **kwargs):
            self.cookies = kwargs["cookies"]

    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.curl_requests.AsyncSession",
        FakeAsyncSession,
    )

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()
    old_client = ExistingClient()
    bot._http = old_client

    await bot._init_http()

    assert old_client.closed is True
    assert isinstance(bot._http, FakeAsyncSession)


@pytest.mark.asyncio
async def test_wait_for_browser_session_ready_waits_for_required_cookies():
    class FakePage:
        def __init__(self):
            self.calls = 0

        async def get_all_cookies(self):
            self.calls += 1
            if self.calls < 3:
                return [{"name": "cf_clearance", "value": "abc"}]
            return [
                {"name": "cf_clearance", "value": "abc"},
                {"name": "BID", "value": "bid"},
                {"name": "_csrf", "value": "csrf"},
            ]

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()

    await bot._wait_for_browser_session_ready(timeout=2.0)

    assert bot.page.calls == 3


@pytest.mark.asyncio
async def test_refresh_session_visits_challenge_page_before_language_refresh():
    class FakePage:
        def __init__(self):
            self.gotos = []
            self.sleeps = []

        async def goto(self, url):
            self.gotos.append(url)

        async def sleep(self, seconds):
            self.sleeps.append(seconds)

        async def get_all_cookies(self):
            return [
                {"name": "BID", "value": "bid"},
                {"name": "_csrf", "value": "csrf"},
            ]

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="EXO", platform="tixcraft", url="https://tixcraft.com/activity/game/26_exotp")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()

    async def fake_current_url():
        return "https://tixcraft.com/activity/game/26_exotp"

    async def fake_init_http():
        return None

    bot._current_url = fake_current_url
    bot._init_http = fake_init_http

    refreshed = await bot._refresh_session("https://tixcraft.com/activity/game/26_exotp")

    assert refreshed is True
    assert bot.page.gotos == [
        "https://tixcraft.com/activity/game/26_exotp",
        "https://tixcraft.com/user/changeLanguage/lang/zh_tw",
    ]
    assert bot.page.sleeps == [3, 2]


@pytest.mark.asyncio
async def test_ensure_session_skips_recent_check():
    class FakeHttp:
        def __init__(self):
            self.calls = 0

        async def get(self, url, timeout=5, allow_redirects=False):
            self.calls += 1
            return SimpleNamespace(status_code=200, headers={})

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot._http = FakeHttp()
    bot._session_check_interval = 999
    bot._last_session_check_at = asyncio.get_running_loop().time()

    await bot._ensure_session()

    assert bot._http.calls == 0


@pytest.mark.asyncio
async def test_ensure_session_force_bypasses_recent_check():
    class FakeHttp:
        def __init__(self):
            self.calls = 0

        async def get(self, url, timeout=5, allow_redirects=False):
            self.calls += 1
            return SimpleNamespace(status_code=200, headers={})

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot._http = FakeHttp()
    bot._session_check_interval = 999
    bot._last_session_check_at = asyncio.get_running_loop().time()

    await bot._ensure_session(force=True)

    assert bot._http.calls == 1


@pytest.mark.asyncio
async def test_resolve_browser_user_agent_retries_on_navigation_reset():
    class FakePage:
        def __init__(self):
            self.calls = 0

        async def evaluate(self, expression):
            assert expression == "navigator.userAgent"
            self.calls += 1
            if self.calls < 3:
                raise RuntimeError("Execution context was destroyed, most likely because of a navigation")
            return "Mozilla/5.0 Tokyo"

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()

    ua = await bot._resolve_browser_user_agent(retries=4, delay=0)

    assert ua == "Mozilla/5.0 Tokyo"
    assert bot.page.calls == 3


def test_split_match_keywords_supports_multiple_separators():
    assert split_match_keywords("2026/09/11|2026/09/12, A區；B區") == [
        "2026/09/11",
        "2026/09/12",
        "A區",
        "B區",
    ]


def test_watch_sleep_seconds_distributes_multi_date_targets():
    assert TixcraftApiBot._watch_sleep_seconds(3.0, 1) == pytest.approx(3.0)
    assert TixcraftApiBot._watch_sleep_seconds(3.0, 2) == pytest.approx(1.5)
    assert TixcraftApiBot._watch_sleep_seconds(1.0, 3) == pytest.approx(0.5)


def test_forbidden_backoff_never_shorter_than_watch_delay(monkeypatch):
    monkeypatch.setattr("ticket_bot.platforms.tixcraft_api.random.uniform", lambda a, b: 0.0)

    assert TixcraftApiBot._forbidden_backoff_seconds(1, 1.5) == pytest.approx(1.5)
    assert TixcraftApiBot._forbidden_backoff_seconds(3, 1.5) == pytest.approx(2.0)
    assert TixcraftApiBot._forbidden_backoff_seconds(6, 1.5) == pytest.approx(8.0)


def test_build_submit_timing_computes_expected_durations():
    timing = TixcraftApiBot._build_submit_timing(
        ticket_url="https://tixcraft.com/ticket/ticket/26_ive/22286/1/1",
        ticket_started_at=10.0,
        ticket_page_loaded_at=10.25,
        captcha_solved_at=11.0,
        post_started_at=11.1,
        post_completed_at=11.45,
    )

    assert timing == {
        "ticket_url": "https://tixcraft.com/ticket/ticket/26_ive/22286/1/1",
        "ticket_page_get_ms": 250.0,
        "captcha_solve_ms": 750.0,
        "ticket_entry_to_submit_ms": 1100.0,
        "submit_post_ms": 350.0,
        "ticket_entry_to_post_response_ms": 1450.0,
    }


def test_matches_any_keyword_matches_any_date():
    assert matches_any_keyword("2026/09/12 (Sat.) 18:00 IVE", "2026/09/11|2026/09/12") is True
    assert matches_any_keyword("2026/09/13 (Sun.) 18:00 IVE", "2026/09/11|2026/09/12") is False


@pytest.mark.asyncio
async def test_select_game_api_supports_multi_date_keywords():
    html = """
    <table id="gameList"><tbody>
      <tr>
        <td>2026/09/11 (Fri.) 19:00</td>
        <td>IVE WORLD TOUR</td>
        <td></td>
        <td><button data-href="/ticket/area/26_ive/22286"></button></td>
      </tr>
      <tr>
        <td>2026/09/12 (Sat.) 18:00</td>
        <td>IVE WORLD TOUR</td>
        <td></td>
        <td><button data-href="/ticket/area/26_ive/22287"></button></td>
      </tr>
    </tbody></table>
    """

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[
            EventConfig(
                name="IVE",
                platform="tixcraft",
                url="https://tixcraft.com/activity/game/26_ive",
                date_keyword="2026/09/12|2026/09/13",
            )
        ],
    )
    bot = TixcraftApiBot(config, config.events[0])

    async def fake_api_get(url, follow_redirects=True):
        return SimpleNamespace(text=html)

    bot._api_get = fake_api_get

    area_url = await bot._select_game_api("https://tixcraft.com/activity/game/26_ive")

    assert area_url == "https://tixcraft.com/ticket/area/26_ive/22287"


@pytest.mark.asyncio
async def test_select_game_candidates_api_can_filter_single_keyword():
    html = """
    <table id="gameList"><tbody>
      <tr>
        <td>2026/09/11 (Fri.) 19:00</td>
        <td>IVE WORLD TOUR</td>
        <td></td>
        <td><button data-href="/ticket/area/26_ive/22286"></button></td>
      </tr>
      <tr>
        <td>2026/09/12 (Sat.) 18:00</td>
        <td>IVE WORLD TOUR</td>
        <td></td>
        <td><button data-href="/ticket/area/26_ive/22287"></button></td>
      </tr>
    </tbody></table>
    """

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[
            EventConfig(
                name="IVE",
                platform="tixcraft",
                url="https://tixcraft.com/activity/game/26_ive",
                date_keyword="2026/09/11|2026/09/12",
            )
        ],
    )
    bot = TixcraftApiBot(config, config.events[0])

    async def fake_api_get(url, follow_redirects=True):
        return SimpleNamespace(text=html)

    bot._api_get = fake_api_get

    candidates = await bot._select_game_candidates_api(
        "https://tixcraft.com/activity/game/26_ive",
        "2026/09/12",
    )

    assert candidates == [
        {
            "text": "2026/09/12 (Sat.) 18:00 IVE WORLD TOUR",
            "href": "https://tixcraft.com/ticket/area/26_ive/22287",
        }
    ]


@pytest.mark.asyncio
async def test_select_area_api_falls_back_to_other_available_area_when_keyword_area_is_sold_out(monkeypatch):
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[
            EventConfig(
                name="IVE",
                platform="tixcraft",
                url="https://tixcraft.com/activity/game/26_ive",
                area_keyword="C21",
            )
        ],
    )
    bot = TixcraftApiBot(config, config.events[0])

    async def fake_api_get(url, follow_redirects=True):
        return SimpleNamespace(text="<html></html>")

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.parse_area_list",
        lambda _html: {
            "available": [
                {"text": "A12 熱賣中", "href": "/ticket/ticket/26_ive/22287/1/1"},
                {"text": "B10 熱賣中", "href": "/ticket/ticket/26_ive/22287/1/2"},
            ],
            "sold_out": ["C21 已售完"],
            "total": 3,
        },
    )

    selected = await bot._select_area_api("https://tixcraft.com/ticket/area/26_ive/22287")

    assert selected == "https://tixcraft.com/ticket/ticket/26_ive/22287/1/1"
    assert bot.last_error == ""


@pytest.mark.asyncio
async def test_select_area_api_can_select_standing_area_keyword(monkeypatch):
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[
            EventConfig(
                name="CP",
                platform="tixcraft",
                url="https://tixcraft.com/activity/game/26_cp",
                area_keyword="特C站區",
            )
        ],
    )
    bot = TixcraftApiBot(config, config.events[0])

    async def fake_api_get(url, follow_redirects=True):
        return SimpleNamespace(text="<html></html>")

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.parse_area_list",
        lambda _html: {
            "available": [
                {"text": "特C站區 4380 熱賣中", "href": "/ticket/ticket/26_cp/22358/3/95"},
            ],
            "sold_out": [],
            "total": 1,
        },
    )

    selected = await bot._select_area_api("https://tixcraft.com/ticket/area/26_cp/22358")

    assert selected == "https://tixcraft.com/ticket/ticket/26_cp/22358/3/95"


@pytest.mark.asyncio
async def test_select_area_api_falls_back_to_other_available_area_when_keyword_area_not_found(monkeypatch):
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[
            EventConfig(
                name="IVE",
                platform="tixcraft",
                url="https://tixcraft.com/activity/game/26_ive",
                area_keyword="Z99",
            )
        ],
    )
    bot = TixcraftApiBot(config, config.events[0])

    async def fake_api_get(url, follow_redirects=True):
        return SimpleNamespace(text="<html></html>")

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.parse_area_list",
        lambda _html: {
            "available": [
                {"text": "A12 熱賣中", "href": "/ticket/ticket/26_ive/22287/1/1"},
                {"text": "B10 熱賣中", "href": "/ticket/ticket/26_ive/22287/1/2"},
            ],
            "sold_out": ["C21 已售完"],
            "total": 3,
        },
    )

    selected = await bot._select_area_api("https://tixcraft.com/ticket/area/26_ive/22287")

    assert selected == "https://tixcraft.com/ticket/ticket/26_ive/22287/1/1"
    assert bot.last_error == ""


@pytest.mark.asyncio
async def test_select_area_api_rotates_available_areas_within_same_area_url(monkeypatch):
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[
            EventConfig(
                name="IVE",
                platform="tixcraft",
                url="https://tixcraft.com/activity/game/26_ive",
                area_keyword="",
            )
        ],
    )
    bot = TixcraftApiBot(config, config.events[0])

    async def fake_api_get(url, follow_redirects=True):
        return SimpleNamespace(text="<html></html>")

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.parse_area_list",
        lambda _html: {
            "available": [
                {"text": "A12 熱賣中", "href": "/ticket/ticket/26_ive/22287/1/1"},
                {"text": "B10 熱賣中", "href": "/ticket/ticket/26_ive/22287/1/2"},
                {"text": "C05 熱賣中", "href": "/ticket/ticket/26_ive/22287/1/3"},
            ],
            "sold_out": [],
            "total": 3,
        },
    )

    area_url = "https://tixcraft.com/ticket/area/26_ive/22287"
    selected1 = await bot._select_area_api(area_url)
    selected2 = await bot._select_area_api(area_url)
    selected3 = await bot._select_area_api(area_url)
    selected4 = await bot._select_area_api(area_url)

    assert selected1 == "https://tixcraft.com/ticket/ticket/26_ive/22287/1/1"
    assert selected2 == "https://tixcraft.com/ticket/ticket/26_ive/22287/1/2"
    assert selected3 == "https://tixcraft.com/ticket/ticket/26_ive/22287/1/3"
    assert selected4 == "https://tixcraft.com/ticket/ticket/26_ive/22287/1/1"


@pytest.mark.asyncio
async def test_select_area_api_rotates_from_keyword_match_to_other_available_areas(monkeypatch):
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[
            EventConfig(
                name="IVE",
                platform="tixcraft",
                url="https://tixcraft.com/activity/game/26_ive",
                area_keyword="C21",
            )
        ],
    )
    bot = TixcraftApiBot(config, config.events[0])

    async def fake_api_get(url, follow_redirects=True):
        return SimpleNamespace(text="<html></html>")

    monkeypatch.setattr(bot, "_api_get", fake_api_get)
    monkeypatch.setattr(
        "ticket_bot.platforms.tixcraft_api.parse_area_list",
        lambda _html: {
            "available": [
                {"text": "A12 熱賣中", "href": "/ticket/ticket/26_ive/22287/1/1"},
                {"text": "C21 熱賣中", "href": "/ticket/ticket/26_ive/22287/1/21"},
                {"text": "B10 熱賣中", "href": "/ticket/ticket/26_ive/22287/1/2"},
            ],
            "sold_out": [],
            "total": 3,
        },
    )

    area_url = "https://tixcraft.com/ticket/area/26_ive/22287"
    selected1 = await bot._select_area_api(area_url)
    selected2 = await bot._select_area_api(area_url)
    selected3 = await bot._select_area_api(area_url)
    selected4 = await bot._select_area_api(area_url)

    assert selected1 == "https://tixcraft.com/ticket/ticket/26_ive/22287/1/21"
    assert selected2 == "https://tixcraft.com/ticket/ticket/26_ive/22287/1/1"
    assert selected3 == "https://tixcraft.com/ticket/ticket/26_ive/22287/1/2"
    assert selected4 == "https://tixcraft.com/ticket/ticket/26_ive/22287/1/21"


@pytest.mark.asyncio
async def test_build_multi_date_watch_targets_keeps_missing_dates():
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[
            EventConfig(
                name="IVE",
                platform="tixcraft",
                url="https://tixcraft.com/activity/game/26_ive",
                date_keyword="2026/09/11|2026/09/12",
            )
        ],
    )
    bot = TixcraftApiBot(config, config.events[0])

    async def fake_refresh(game_url, target):
        if target["keyword"] == "2026/09/11":
            return {
                "keyword": target["keyword"],
                "text": "2026/09/11 (Fri.) 19:00 IVE WORLD TOUR",
                "href": "https://tixcraft.com/ticket/area/26_ive/22286",
                "visits": target.get("visits", 0),
            }
        return {
            "keyword": target["keyword"],
            "text": target["keyword"],
            "href": None,
            "visits": target.get("visits", 0),
        }

    bot._refresh_watch_target = fake_refresh

    targets = await bot._build_multi_date_watch_targets(
        "https://tixcraft.com/activity/game/26_ive",
        ["2026/09/11", "2026/09/12"],
    )

    assert targets == [
        {
            "keyword": "2026/09/11",
            "text": "2026/09/11 (Fri.) 19:00 IVE WORLD TOUR",
            "href": "https://tixcraft.com/ticket/area/26_ive/22286",
            "visits": 0,
        },
        {
            "keyword": "2026/09/12",
            "text": "2026/09/12",
            "href": None,
            "visits": 0,
        },
    ]


@pytest.mark.asyncio
async def test_ensure_watch_target_keeps_existing_href():
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[
            EventConfig(
                name="IVE",
                platform="tixcraft",
                url="https://tixcraft.com/activity/game/26_ive",
                date_keyword="2026/09/11|2026/09/12",
            )
        ],
    )
    bot = TixcraftApiBot(config, config.events[0])
    target = {
        "keyword": "2026/09/11",
        "text": "2026/09/11 (Fri.) 19:00 IVE WORLD TOUR",
        "href": "https://tixcraft.com/ticket/area/26_ive/22286",
        "visits": 3,
    }

    async def fake_refresh(game_url, target):
        raise AssertionError("unexpected refresh")

    bot._refresh_watch_target = fake_refresh

    result = await bot._ensure_watch_target(
        "https://tixcraft.com/activity/game/26_ive",
        target,
    )

    assert result == target


@pytest.mark.asyncio
async def test_ensure_watch_target_refreshes_missing_href():
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[
            EventConfig(
                name="IVE",
                platform="tixcraft",
                url="https://tixcraft.com/activity/game/26_ive",
                date_keyword="2026/09/11|2026/09/12",
            )
        ],
    )
    bot = TixcraftApiBot(config, config.events[0])
    target = {
        "keyword": "2026/09/11",
        "text": "2026/09/11",
        "href": None,
        "visits": 0,
    }
    refreshed = {
        "keyword": "2026/09/11",
        "text": "2026/09/11 (Fri.) 19:00 IVE WORLD TOUR",
        "href": "https://tixcraft.com/ticket/area/26_ive/22286",
        "visits": 0,
    }

    async def fake_refresh(game_url, incoming_target):
        assert incoming_target == target
        return refreshed

    bot._refresh_watch_target = fake_refresh

    result = await bot._ensure_watch_target(
        "https://tixcraft.com/activity/game/26_ive",
        target,
    )

    assert result == refreshed


@pytest.mark.asyncio
async def test_handle_watch_forbidden_rebuilds_session_on_third_strike(monkeypatch):
    monkeypatch.setattr("ticket_bot.platforms.tixcraft_api.random.uniform", lambda a, b: 0.0)

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="IVE", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ive")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    target = {
        "keyword": "2026/09/11",
        "text": "2026/09/11 (Fri.) 19:00 IVE WORLD TOUR",
        "href": "https://tixcraft.com/ticket/area/26_ive/22286",
        "forbidden_streak": 2,
    }
    calls: list[str] = []

    async def fake_rebuild():
        calls.append("rebuild")
        return True

    bot._rebuild_api_session = fake_rebuild

    updated, backoff = await bot._handle_watch_forbidden(
        "https://tixcraft.com/activity/game/26_ive",
        target,
        round_num=9,
        watch_delay=1.5,
        multi_date_watch=True,
    )

    assert updated["forbidden_streak"] == 3
    assert calls == ["rebuild"]
    assert backoff == pytest.approx(2.0)


@pytest.mark.asyncio
async def test_handle_watch_forbidden_rotates_proxy_on_fifth_strike(monkeypatch):
    monkeypatch.setattr("ticket_bot.platforms.tixcraft_api.random.uniform", lambda a, b: 0.0)

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        proxy=ProxyConfig(enabled=True, rotate=False, servers=["http://proxy.example:3128"]),
        events=[EventConfig(name="IVE", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ive")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    target = {
        "keyword": "2026/09/11",
        "text": "2026/09/11 (Fri.) 19:00 IVE WORLD TOUR",
        "href": "https://tixcraft.com/ticket/area/26_ive/22286",
        "forbidden_streak": 4,
    }
    calls: list[str] = []

    def fake_rotate():
        calls.append("rotate")
        return True

    async def fake_rebuild():
        calls.append("rebuild")
        return True

    bot._rotate_api_proxy = fake_rotate
    bot._rebuild_api_session = fake_rebuild

    updated, backoff = await bot._handle_watch_forbidden(
        "https://tixcraft.com/activity/game/26_ive",
        target,
        round_num=11,
        watch_delay=1.5,
        multi_date_watch=True,
    )

    assert updated["forbidden_streak"] == 5
    assert calls == ["rotate", "rebuild"]
    assert backoff == pytest.approx(8.0)


@pytest.mark.asyncio
async def test_handle_watch_forbidden_rotates_again_on_tenth_strike(monkeypatch):
    monkeypatch.setattr("ticket_bot.platforms.tixcraft_api.random.uniform", lambda a, b: 0.0)

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        proxy=ProxyConfig(enabled=True, rotate=True, servers=["http://proxy1:3128", "http://proxy2:3128"]),
        events=[EventConfig(name="IVE", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ive")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    target = {
        "keyword": "2026/09/11",
        "text": "2026/09/11 (Fri.) 19:00 IVE WORLD TOUR",
        "href": "https://tixcraft.com/ticket/area/26_ive/22286",
        "forbidden_streak": 9,
    }
    calls: list[str] = []

    def fake_rotate():
        calls.append("rotate")
        return True

    async def fake_rebuild():
        calls.append("rebuild")
        return True

    bot._rotate_api_proxy = fake_rotate
    bot._rebuild_api_session = fake_rebuild

    updated, backoff = await bot._handle_watch_forbidden(
        "https://tixcraft.com/activity/game/26_ive",
        target,
        round_num=21,
        watch_delay=1.5,
        multi_date_watch=True,
    )

    assert updated["forbidden_streak"] == 10
    assert calls == ["rotate", "rebuild"]
    assert backoff == pytest.approx(8.0)


def test_rotate_api_proxy_advances_to_next_server():
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        proxy=ProxyConfig(
            enabled=True,
            rotate=True,
            servers=[
                "http://proxy1.example:10001",
                "http://proxy2.example:10002",
                "http://proxy3.example:10003",
            ],
        ),
        events=[EventConfig(name="IVE", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ive")],
    )
    bot = TixcraftApiBot(config, config.events[0])

    assert bot._proxy_server == "http://proxy1.example:10001"
    assert bot._rotate_api_proxy() is True
    assert bot._proxy_server == "http://proxy2.example:10002"
    assert bot._rotate_api_proxy() is True
    assert bot._proxy_server == "http://proxy3.example:10003"


@pytest.mark.asyncio
async def test_handle_game_page_blocked_rotates_again_on_tenth_strike():
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        proxy=ProxyConfig(enabled=True, rotate=True, servers=["http://proxy1:3128", "http://proxy2:3128"]),
        events=[EventConfig(name="IVE", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ive")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot._game_block_streak = 9
    calls: list[str] = []

    def fake_rotate():
        calls.append("rotate")
        return True

    async def fake_rebuild():
        calls.append("rebuild")
        return True

    bot._rotate_api_proxy = fake_rotate
    bot._rebuild_api_session = fake_rebuild

    await bot._handle_game_page_blocked("https://tixcraft.com/activity/game/26_ive", 403)

    assert bot._game_block_streak == 10
    assert calls == ["rotate", "rebuild"]


@pytest.mark.asyncio
async def test_handle_game_page_blocked_raises_session_failover_when_enabled():
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="IVE", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ive")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.enable_session_failover(True, block_streak=2)
    bot._game_block_streak = 1

    with pytest.raises(SessionFailoverRequiredError, match="切換到下一組 session"):
        await bot._handle_game_page_blocked("https://tixcraft.com/activity/game/26_ive", 403)


@pytest.mark.asyncio
async def test_handle_game_page_blocked_refreshes_identify_via_game_page():
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="EXO", platform="tixcraft", url="https://tixcraft.com/activity/game/26_exotp")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot._game_block_streak = 6
    calls = []

    async def fake_refresh_session(challenge_url=""):
        calls.append(challenge_url)
        return True

    bot._refresh_session = fake_refresh_session

    await bot._handle_game_page_blocked("https://tixcraft.com/activity/game/26_exotp", 401)

    assert bot._game_block_streak == 7
    assert calls == ["https://tixcraft.com/activity/game/26_exotp"]


@pytest.mark.asyncio
async def test_handle_watch_forbidden_treats_401_as_blocked(monkeypatch):
    monkeypatch.setattr("ticket_bot.platforms.tixcraft_api.random.uniform", lambda a, b: 0.0)

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="IVE", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ive")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    target = {
        "keyword": "2026/09/11",
        "text": "2026/09/11 (Fri.) 19:00 IVE WORLD TOUR",
        "href": "https://tixcraft.com/ticket/area/26_ive/22286",
        "forbidden_streak": 2,
    }
    calls: list[str] = []

    async def fake_rebuild():
        calls.append("rebuild")
        return True

    bot._rebuild_api_session = fake_rebuild

    updated, backoff = await bot._handle_watch_forbidden(
        "https://tixcraft.com/activity/game/26_ive",
        target,
        status_code=401,
        round_num=9,
        watch_delay=1.5,
        multi_date_watch=True,
    )

    assert updated["forbidden_streak"] == 3
    assert calls == ["rebuild"]
    assert backoff == pytest.approx(2.0)


@pytest.mark.asyncio
async def test_handle_watch_forbidden_refreshes_identify_via_target_href(monkeypatch):
    monkeypatch.setattr("ticket_bot.platforms.tixcraft_api.random.uniform", lambda a, b: 0.0)

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="EXO", platform="tixcraft", url="https://tixcraft.com/activity/game/26_exotp")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    target = {
        "keyword": "2026/05/09",
        "text": "2026/05/09 (Sat.) 19:00 EXO PLANET",
        "href": "https://tixcraft.com/ticket/area/26_exotp/12345",
        "forbidden_streak": 6,
    }
    calls = []

    async def fake_refresh_session(challenge_url=""):
        calls.append(challenge_url)
        return True

    bot._refresh_session = fake_refresh_session

    updated, backoff = await bot._handle_watch_forbidden(
        "https://tixcraft.com/activity/game/26_exotp",
        target,
        status_code=401,
        round_num=9,
        watch_delay=1.5,
        multi_date_watch=False,
    )

    assert updated["forbidden_streak"] == 7
    assert calls == ["https://tixcraft.com/ticket/area/26_exotp/12345"]
    assert backoff == pytest.approx(8.0)


@pytest.mark.asyncio
async def test_select_game_candidates_treats_401_as_blocked(monkeypatch):
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="IVE", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ive")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    calls: list[int] = []

    async def fake_api_get(url, follow_redirects=False):
        return SimpleNamespace(status_code=401, text='{"response":"identify"}')

    async def fake_handle_blocked(game_url, status_code):
        calls.append(status_code)

    bot._api_get = fake_api_get
    bot._handle_game_page_blocked = fake_handle_blocked

    result = await bot._select_game_candidates_api("https://tixcraft.com/activity/game/26_ive")

    assert result == []
    assert calls == [401]


@pytest.mark.asyncio
async def test_select_game_candidates_handles_proxy_error_without_crashing():
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="IVE", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ive")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    calls: list[str] = []

    async def fake_api_get(url, follow_redirects=False):
        raise RuntimeError("CONNECT tunnel failed, response 502")

    async def fake_handle_proxy_error(url, exc):
        calls.append(f"{url}|{exc}")

    bot._api_get = fake_api_get
    bot._handle_proxy_transport_error = fake_handle_proxy_error

    result = await bot._select_game_candidates_api("https://tixcraft.com/activity/game/26_ive")

    assert result == []
    assert calls == [
        "https://tixcraft.com/activity/game/26_ive|CONNECT tunnel failed, response 502"
    ]


@pytest.mark.asyncio
async def test_select_game_candidates_raises_session_failover_on_repeated_proxy_error():
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="IVE", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ive")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.enable_session_failover(True, proxy_error_streak=2)
    bot._proxy_error_streak = 1

    async def fake_api_get(url, follow_redirects=False):
        raise RuntimeError("CONNECT tunnel failed, response 502")

    async def fake_rebuild():
        return True

    bot._api_get = fake_api_get
    bot._rebuild_api_session = fake_rebuild

    with pytest.raises(SessionFailoverRequiredError, match="proxy 連線持續異常"):
        await bot._select_game_candidates_api("https://tixcraft.com/activity/game/26_ive")


@pytest.mark.asyncio
async def test_resolve_browser_user_agent_falls_back_on_other_errors():
    class FakePage:
        async def evaluate(self, expression):
            assert expression == "navigator.userAgent"
            raise RuntimeError("page already closed")

    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="ITZY", platform="tixcraft", url="https://tixcraft.com/activity/game/26_itzy")],
    )
    bot = TixcraftApiBot(config, config.events[0])
    bot.page = FakePage()

    ua = await bot._resolve_browser_user_agent(retries=2, delay=0)

    assert ua == DEFAULT_API_USER_AGENT
