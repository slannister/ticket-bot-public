import click
import pytest

from ticket_bot.cli import _resolve_login_session, _run_single_session
from ticket_bot.config import AppConfig, EventConfig, SessionConfig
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
