import asyncio
import textwrap

from click.testing import CliRunner

from ticket_bot.cli import cli


def _write_parallel_config(tmp_path, *, sale_time: str = "2026-01-01T00:00:00+08:00") -> str:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        textwrap.dedent(
            f"""\
            events:
              - name: "Parallel Event"
                platform: tixcraft
                url: "https://tixcraft.com/activity/game/parallel_event"
                ticket_count: 1
                date_keyword: ""
                area_keyword: ""
                sale_time: "{sale_time}"

            browser:
              engine: nodriver
              headless: true
              user_data_dir: "./chrome_profile"
              pre_warm: true
              lang: "zh-TW"
              executable_path: ""
              api_mode: "full"

            captcha:
              engine: ddddocr

            notifications:
              telegram:
                enabled: false
              discord:
                enabled: false

            proxy:
              enabled: false

            sessions:
              - name: "account_a"
                user_data_dir: "./profile_a"
              - name: "account_b"
                user_data_dir: "./profile_b"
            """
        ),
        encoding="utf-8",
    )
    return str(config_path)


def test_run_api_parallel_waits_for_all_sessions(monkeypatch, tmp_path):
    config_path = _write_parallel_config(tmp_path)
    completed: list[str] = []
    canceled: list[str] = []
    use_api_values: list[bool] = []

    async def fake_run_single_session(_cfg, _ev, session, _dry_run, use_api=False):
        use_api_values.append(use_api)
        try:
            if session.name == "account_b":
                await asyncio.sleep(0.02)
            completed.append(session.name)
            return True
        except asyncio.CancelledError:
            canceled.append(session.name)
            raise

    monkeypatch.setattr("ticket_bot.cli._run_single_session", fake_run_single_session)

    result = CliRunner().invoke(cli, ["--config", config_path, "run", "--api", "--parallel"])

    assert result.exit_code == 0, result.output
    assert completed == ["account_a", "account_b"]
    assert canceled == []
    assert use_api_values == [True, True]


def test_countdown_api_parallel_waits_for_all_sessions(monkeypatch, tmp_path):
    config_path = _write_parallel_config(tmp_path)
    created_use_api_values: list[bool] = []
    started: list[str] = []
    prewarmed: list[str] = []
    completed: list[str] = []

    class FakeCountdownBot:
        def __init__(self, session_name: str):
            self.session_name = session_name

        async def start_browser(self):
            started.append(self.session_name)

        async def pre_warm(self):
            prewarmed.append(self.session_name)

        async def run(self):
            if self.session_name == "account_b":
                await asyncio.sleep(0.02)
            completed.append(self.session_name)
            return True

        async def close(self):
            return None

    def fake_create_platform_bot(_cfg, _ev, session, use_api=False):
        created_use_api_values.append(use_api)
        return FakeCountdownBot(session.name)

    async def fake_countdown_activate(_sale_time, action, latency_ms=None, burst=True):
        await action()

    monkeypatch.setattr("ticket_bot.cli._create_platform_bot", fake_create_platform_bot)
    monkeypatch.setattr("ticket_bot.utils.timer.countdown_activate", fake_countdown_activate)

    result = CliRunner().invoke(cli, ["--config", config_path, "countdown", "--api", "--parallel"])

    assert result.exit_code == 0, result.output
    assert created_use_api_values == [True, True]
    assert started == ["account_a", "account_b"]
    assert prewarmed == ["account_a", "account_b"]
    assert completed == ["account_a", "account_b"]


def test_countdown_api_parallel_reports_each_session_result(monkeypatch, tmp_path):
    config_path = _write_parallel_config(tmp_path)

    class FakeCountdownBot:
        def __init__(self, session_name: str):
            self.session_name = session_name

        async def start_browser(self):
            return None

        async def pre_warm(self):
            return None

        async def run(self):
            return self.session_name == "account_a"

        async def close(self):
            return None

    def fake_create_platform_bot(_cfg, _ev, session, use_api=False):
        return FakeCountdownBot(session.name)

    async def fake_countdown_activate(_sale_time, action, latency_ms=None, burst=True):
        await action()

    monkeypatch.setattr("ticket_bot.cli._create_platform_bot", fake_create_platform_bot)
    monkeypatch.setattr("ticket_bot.utils.timer.countdown_activate", fake_countdown_activate)

    result = CliRunner().invoke(cli, ["--config", config_path, "countdown", "--api", "--parallel"])

    assert result.exit_code == 0, result.output
    assert "[account_a] API 倒數搶票成功" in result.output
    assert "[account_b] API 倒數搶票失敗" in result.output


def test_countdown_api_parallel_disables_timer_burst_for_full_run(monkeypatch, tmp_path):
    config_path = _write_parallel_config(tmp_path)
    completed: list[str] = []
    burst_values: list[bool] = []

    class FakeCountdownBot:
        def __init__(self, session_name: str):
            self.session_name = session_name

        async def start_browser(self):
            return None

        async def pre_warm(self):
            return None

        async def run(self):
            completed.append(self.session_name)
            return True

        async def close(self):
            return None

    def fake_create_platform_bot(_cfg, _ev, session, use_api=False):
        return FakeCountdownBot(session.name)

    async def fake_countdown_activate(_sale_time, action, latency_ms=None, burst=True):
        burst_values.append(burst)
        runs = 4 if burst else 1
        for _ in range(runs):
            await action()

    monkeypatch.setattr("ticket_bot.cli._create_platform_bot", fake_create_platform_bot)
    monkeypatch.setattr("ticket_bot.utils.timer.countdown_activate", fake_countdown_activate)

    result = CliRunner().invoke(cli, ["--config", config_path, "countdown", "--api", "--parallel"])

    assert result.exit_code == 0, result.output
    assert burst_values == [False]
    assert completed == ["account_a", "account_b"]
