import pytest

from ticket_bot.config import AppConfig, BrowserConfig, EventConfig
from ticket_bot.platforms.tixcraft import LoginRequiredError, TixcraftBot


class _DummyEngine:
    async def launch(self, **kwargs):
        return None

    async def new_page(self, url: str = ""):
        return None

    async def close(self):
        return None


class _SequencedPage:
    def __init__(self, urls: list[str]):
        self._urls = list(urls)
        self._idx = 0
        self.goto_calls: list[str] = []

    async def current_url(self) -> str:
        return self._urls[min(self._idx, len(self._urls) - 1)]

    async def sleep(self, _seconds: float) -> None:
        if self._idx < len(self._urls) - 1:
            self._idx += 1

    async def goto(self, url: str) -> None:
        self.goto_calls.append(url)
        self._urls.append(url)
        self._idx = len(self._urls) - 1

    async def evaluate(self, expression: str):
        if expression == "document.documentElement.outerHTML":
            cur = await self.current_url()
            if "login" in cur or "facebook.com" in cur or "accounts.google.com" in cur:
                return '<form id="login-form">login</form>'
            return "<html><body>ok</body></html>"
        return None


class _TransientLoginCheckPage(_SequencedPage):
    def __init__(self, urls: list[str], transient_checks: int):
        super().__init__(urls)
        self._transient_checks = transient_checks

    async def evaluate(self, expression: str):
        if expression == "document.documentElement.outerHTML":
            cur = await self.current_url()
            if "login" in cur or "facebook.com" in cur or "accounts.google.com" in cur:
                return '<form id="login-form">login</form>'
            if self._transient_checks > 0:
                self._transient_checks -= 1
                return '<nav><a href="/login">會員登入</a></nav>'
            return '<header><a href="/user/profile">會員中心</a></header>'
        return await super().evaluate(expression)


class _UrlEscapedButStillLoggedOutPage(_SequencedPage):
    async def evaluate(self, expression: str):
        if expression == "document.documentElement.outerHTML":
            return '<nav><a href="/login">會員登入</a></nav>'
        return await super().evaluate(expression)


def _make_bot(monkeypatch, urls: list[str]) -> TixcraftBot:
    monkeypatch.setattr("ticket_bot.platforms.tixcraft.create_engine", lambda _name: _DummyEngine())
    cfg = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="e", platform="tixcraft", url="https://tixcraft.com/activity/game/26_demo")],
    )
    bot = TixcraftBot(cfg, cfg.events[0])
    bot.page = _SequencedPage(urls)
    return bot


@pytest.mark.asyncio
async def test_wait_for_login_returns_true_after_login_redirect(monkeypatch):
    bot = _make_bot(
        monkeypatch,
        [
            "https://accounts.google.com/signin",
            "https://tixcraft.com/activity/game/26_demo",
        ],
    )

    ok = await bot._wait_for_login(timeout=4.0)

    assert ok is True


@pytest.mark.asyncio
async def test_wait_for_login_requires_login_signals_to_disappear(monkeypatch):
    bot = _make_bot(
        monkeypatch,
        [
            "https://accounts.google.com/signin",
            "https://tixcraft.com/activity/game/26_demo",
        ],
    )
    bot.page = _UrlEscapedButStillLoggedOutPage(
        [
            "https://accounts.google.com/signin",
            "https://tixcraft.com/activity/game/26_demo",
        ]
    )

    ok = await bot._wait_for_login(timeout=4.0)

    assert ok is False


@pytest.mark.asyncio
async def test_ensure_login_gate_raises_when_login_not_completed(monkeypatch):
    bot = _make_bot(monkeypatch, ["https://tixcraft.com/login"])

    async def _always_fail_login(*, timeout: float = 120.0) -> bool:
        assert timeout == 1.0
        return False

    monkeypatch.setattr(bot, "_wait_for_login", _always_fail_login)

    with pytest.raises(LoginRequiredError):
        await bot.ensure_login_gate(timeout=1.0)


@pytest.mark.asyncio
async def test_ensure_login_gate_tolerates_transient_false_positive(monkeypatch):
    monkeypatch.setattr("ticket_bot.platforms.tixcraft.create_engine", lambda _name: _DummyEngine())
    cfg = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[EventConfig(name="e", platform="tixcraft", url="https://tixcraft.com/activity/game/26_demo")],
    )
    bot = TixcraftBot(cfg, cfg.events[0])
    bot.page = _TransientLoginCheckPage(
        [
            "https://tixcraft.com/login",
            "https://tixcraft.com/activity/game/26_demo",
        ],
        transient_checks=2,
    )
    async def _login_ok(*, timeout: float = 120.0) -> bool:
        assert timeout == 4.0
        return True
    monkeypatch.setattr(bot, "_wait_for_login", _login_ok)

    await bot.ensure_login_gate(timeout=4.0)
