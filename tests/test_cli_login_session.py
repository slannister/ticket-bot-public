import click
import pytest

from ticket_bot.cli import _resolve_login_session, _run_single_session
from ticket_bot.config import AppConfig, BrowserConfig, EventConfig, SessionConfig
from ticket_bot.platforms.tixcraft_api import LoginExpiredError
from ticket_bot.platforms.tixcraft import LoginRequiredError


def test_resolve_login_session_uses_first_when_not_specified():
    cfg = AppConfig(
        sessions=[
            SessionConfig(name="alpha", user_data_dir="./profile_a"),
            SessionConfig(name="beta", user_data_dir="./profile_b"),
        ]
    )

    selected = _resolve_login_session(cfg, "")

    assert selected.name == "alpha"


def test_resolve_login_session_selects_named_session():
    cfg = AppConfig(
        sessions=[
            SessionConfig(name="alpha", user_data_dir="./profile_a"),
            SessionConfig(name="beta", user_data_dir="./profile_b"),
        ]
    )

    selected = _resolve_login_session(cfg, "beta")

    assert selected.user_data_dir == "./profile_b"


def test_resolve_login_session_raises_for_unknown_name():
    cfg = AppConfig(
        sessions=[
            SessionConfig(name="alpha", user_data_dir="./profile_a"),
            SessionConfig(name="beta", user_data_dir="./profile_b"),
        ]
    )

    try:
        _resolve_login_session(cfg, "missing")
        assert False, "expected ClickException"
    except click.ClickException as exc:
        assert "找不到 session" in exc.message


class _LoginGateFailBot:
    async def start_browser(self):
        return None

    async def pre_warm(self):
        return None

    async def ensure_login_gate(self):
        raise LoginRequiredError("登入未完成，run 已中止")

    async def close(self):
        return None


class _HeadlessLoginRequiredBot:
    def __init__(self):
        self.ensure_login_gate_called = False

    async def start_browser(self):
        return None

    async def pre_warm(self):
        return None

    async def _is_login_required(self):
        return True

    async def ensure_login_gate(self):
        self.ensure_login_gate_called = True
        raise AssertionError("headless dry-run should stop before waiting for interactive login")

    async def close(self):
        return None


class _LoginExpiredRunBot:
    async def run(self):
        raise LoginExpiredError("tixcraft 登入已過期，請重新 login")

    async def close(self):
        return None


@pytest.mark.asyncio
async def test_run_single_session_returns_false_when_login_gate_fails(monkeypatch):
    cfg = AppConfig(events=[EventConfig(name="ph1", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ph1")])
    ev = cfg.events[0]
    session = SessionConfig(name="s1", user_data_dir="./profile_s1")

    monkeypatch.setattr("ticket_bot.cli._create_platform_bot", lambda *_args, **_kwargs: _LoginGateFailBot())
    output: list[str] = []
    monkeypatch.setattr("ticket_bot.cli.click.echo", lambda msg: output.append(str(msg)))

    result = await _run_single_session(cfg, ev, session, dry_run=True, use_api=False)

    assert result is False
    assert any("登入未完成，run 已中止" in line for line in output)


@pytest.mark.asyncio
async def test_run_single_session_headless_dry_run_stops_before_login_wait(monkeypatch):
    cfg = AppConfig(
        browser=BrowserConfig(headless=True),
        events=[EventConfig(name="ph1", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ph1")],
    )
    ev = cfg.events[0]
    session = SessionConfig(name="s1", user_data_dir="./profile_s1")
    fake_bot = _HeadlessLoginRequiredBot()

    monkeypatch.setattr("ticket_bot.cli._create_platform_bot", lambda *_args, **_kwargs: fake_bot)
    output: list[str] = []
    monkeypatch.setattr("ticket_bot.cli.click.echo", lambda msg: output.append(str(msg)))

    result = await _run_single_session(cfg, ev, session, dry_run=True, use_api=True)

    assert result is False
    assert fake_bot.ensure_login_gate_called is False
    assert any("headless 模式偵測到未登入" in line for line in output)


@pytest.mark.asyncio
async def test_run_single_session_reports_api_login_expired(monkeypatch):
    cfg = AppConfig(events=[EventConfig(name="ph1", platform="tixcraft", url="https://tixcraft.com/activity/game/26_ph1")])
    ev = cfg.events[0]
    session = SessionConfig(name="s1", user_data_dir="./profile_s1")

    monkeypatch.setattr("ticket_bot.cli._create_platform_bot", lambda *_args, **_kwargs: _LoginExpiredRunBot())
    output: list[str] = []
    monkeypatch.setattr("ticket_bot.cli.click.echo", lambda msg: output.append(str(msg)))

    result = await _run_single_session(cfg, ev, session, dry_run=False, use_api=True)

    assert result is False
    assert any("tixcraft 登入已過期" in line for line in output)
