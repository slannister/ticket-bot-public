import json
import signal
from types import SimpleNamespace

import pytest

from ticket_bot.browser import nodriver_engine as nodriver_engine_module
from ticket_bot.browser.nodriver_engine import NodriverEngine, NodriverPage


def test_patch_nodriver_cdp_parse_noise_swallows_extra_info_keyerror(monkeypatch):
    import nodriver.cdp.util as cdp_util

    calls: list[str] = []

    def fake_parse_json_event(message):
        calls.append(str(message.get("method", "")))
        raise KeyError("sameParty")

    monkeypatch.setattr(cdp_util, "parse_json_event", fake_parse_json_event)
    monkeypatch.setattr(nodriver_engine_module, "_NODRIVER_PARSE_PATCHED", False)

    nodriver_engine_module._patch_nodriver_cdp_parse_noise()

    # Noisy ExtraInfo event should be swallowed.
    result = cdp_util.parse_json_event(
        {"method": "Network.requestWillBeSentExtraInfo", "params": {}}
    )
    assert result is None

    # Non-ExtraInfo event should still raise, preserving real parse issues.
    with pytest.raises(KeyError):
        cdp_util.parse_json_event({"method": "Page.loadEventFired", "params": {}})

    assert calls == ["Network.requestWillBeSentExtraInfo", "Page.loadEventFired"]


@pytest.mark.asyncio
async def test_nodriver_page_accepts_javascript_dialogs():
    class FakePage:
        def __init__(self):
            self.handlers = {}
            self.sent = []

        def add_handler(self, event_type, handler):
            self.handlers[event_type] = handler

        async def send(self, command):
            self.sent.append(next(command))
            return None

    fake_page = FakePage()
    page = NodriverPage(fake_page)
    handler = next(iter(fake_page.handlers.values()))

    await handler(SimpleNamespace(message="驗證碼不正確", type_=SimpleNamespace(value="alert")))

    assert page._dialog_messages == ["驗證碼不正確"]
    assert fake_page.sent == [
        {"method": "Page.handleJavaScriptDialog", "params": {"accept": True}}
    ]


@pytest.mark.asyncio
async def test_nodriver_page_dismisses_destructive_confirm_dialogs():
    class FakePage:
        def __init__(self):
            self.handlers = {}
            self.sent = []

        def add_handler(self, event_type, handler):
            self.handlers[event_type] = handler

        async def send(self, command):
            self.sent.append(next(command))
            return None

    fake_page = FakePage()
    NodriverPage(fake_page)
    handler = next(iter(fake_page.handlers.values()))

    await handler(
        SimpleNamespace(
            message="此動作將會刪除此筆訂單中所有票券\n\n確定要取消整筆訂單嗎？",
            type_=SimpleNamespace(value="confirm"),
        )
    )

    assert fake_page.sent == [
        {"method": "Page.handleJavaScriptDialog", "params": {"accept": False}}
    ]


@pytest.mark.asyncio
async def test_nodriver_get_all_cookies_uses_cdp_and_includes_httponly():
    class FakePage:
        def __init__(self):
            self.sent = []

        async def send(self, command):
            self.sent.append(next(command))
            return {
                "cookies": [
                    {
                        "name": "TIXUISID",
                        "value": "sid",
                        "domain": "tixcraft.com",
                        "path": "/",
                        "httpOnly": True,
                        "secure": True,
                    },
                    {
                        "name": "eps_sid",
                        "value": "eps",
                        "domain": ".tixcraft.com",
                        "path": "/",
                        "httpOnly": True,
                        "secure": True,
                    },
                    {
                        "name": "SID",
                        "value": "google",
                        "domain": ".google.com",
                        "path": "/",
                        "httpOnly": True,
                        "secure": True,
                    },
                ]
            }

        async def evaluate(self, expression, return_by_value=True):
            if "location.hostname" in expression:
                return '"tixcraft.com"'
            if "location.protocol" in expression:
                return "true"
            return "[]"

        def add_handler(self, _event_type, _handler):
            return None

    page = NodriverPage(FakePage())

    cookies = await page.get_all_cookies()

    assert page._page.sent == [{"method": "Network.getAllCookies", "params": {}}]
    assert {cookie["name"]: cookie for cookie in cookies} == {
        "TIXUISID": {
            "name": "TIXUISID",
            "value": "sid",
            "domain": "tixcraft.com",
            "path": "/",
            "httpOnly": True,
            "secure": True,
        },
        "eps_sid": {
            "name": "eps_sid",
            "value": "eps",
            "domain": ".tixcraft.com",
            "path": "/",
            "httpOnly": True,
            "secure": True,
        },
    }


@pytest.mark.asyncio
async def test_nodriver_get_all_cookies_falls_back_to_document_cookie_when_cdp_fails():
    class FakePage:
        def __init__(self):
            self.send_calls = 0

        async def send(self, command):
            self.send_calls += 1
            next(command)
            raise RuntimeError("cdp cookie read failed")

        async def evaluate(self, expression, return_by_value=True):
            if "document.cookie" in expression:
                return '[{"name":"_ga","value":"GA1"}]'
            if "location.hostname" in expression:
                return '"tixcraft.com"'
            if "location.protocol" in expression:
                return "true"
            return "null"

        def add_handler(self, _event_type, _handler):
            return None

    page = NodriverPage(FakePage())

    cookies = await page.get_all_cookies()

    assert page._page.send_calls == 1
    assert cookies == [
        {
            "name": "_ga",
            "value": "GA1",
            "domain": "tixcraft.com",
            "path": "/",
            "httpOnly": False,
            "secure": True,
        }
    ]


@pytest.mark.asyncio
async def test_nodriver_launch_retries_on_connect_refused(monkeypatch, tmp_path):
    engine = NodriverEngine()
    calls = {"count": 0}

    class _FakeBrowser:
        def stop(self):
            return None

    async def fake_start(**_kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise Exception("Failed to connect to browser")
        return _FakeBrowser()

    async def fake_sleep(_seconds: float):
        return None

    monkeypatch.setattr("ticket_bot.browser.nodriver_engine.uc.start", fake_start)
    monkeypatch.setattr("ticket_bot.browser.nodriver_engine.asyncio.sleep", fake_sleep)

    await engine.launch(
        headless=True,
        user_data_dir=str(tmp_path / "profile"),
        executable_path="",
        lang="zh-TW",
    )

    assert calls["count"] == 2


@pytest.mark.asyncio
async def test_nodriver_launch_does_not_retry_non_retryable_error(monkeypatch, tmp_path):
    engine = NodriverEngine()
    calls = {"count": 0}

    async def fake_start(**_kwargs):
        calls["count"] += 1
        raise Exception("invalid chrome flags")

    async def fake_sleep(_seconds: float):
        return None

    monkeypatch.setattr("ticket_bot.browser.nodriver_engine.uc.start", fake_start)
    monkeypatch.setattr("ticket_bot.browser.nodriver_engine.asyncio.sleep", fake_sleep)

    with pytest.raises(RuntimeError, match="invalid chrome flags"):
        await engine.launch(
            headless=True,
            user_data_dir=str(tmp_path / "profile"),
            executable_path="",
            lang="zh-TW",
        )

    assert calls["count"] == 1


# ---------------------------------------------------------------------------
# _force_session_restore 測試
# ---------------------------------------------------------------------------


def test_force_session_restore_sets_crashed_exit_type(tmp_path):
    """啟動前應將 exit_type 設為 Crashed 以保留 session cookie"""
    default_dir = tmp_path / "Default"
    default_dir.mkdir()
    prefs = {"profile": {"exit_type": "Normal", "exited_cleanly": True}}
    (default_dir / "Preferences").write_text(json.dumps(prefs))

    NodriverEngine._force_session_restore(str(tmp_path))

    result = json.loads((default_dir / "Preferences").read_text())
    assert result["profile"]["exit_type"] == "Crashed"
    assert result["profile"]["exited_cleanly"] is False


def test_force_session_restore_no_prefs_file(tmp_path):
    """沒有 Preferences 檔案時不應報錯"""
    NodriverEngine._force_session_restore(str(tmp_path))  # 不拋例外即通過


def test_force_session_restore_empty_dir():
    """空字串 user_data_dir 不應報錯"""
    NodriverEngine._force_session_restore("")  # 不拋例外即通過


# ---------------------------------------------------------------------------
# close() 優雅關閉測試
# ---------------------------------------------------------------------------


class _FakeConnection:
    """模擬 nodriver Connection，記錄 CDP 呼叫"""

    def __init__(self):
        self.sent_commands = []

    async def send(self, cmd):
        self.sent_commands.append(type(cmd).__name__ if not callable(cmd) else str(cmd))


class _FakeBrowserForClose:
    """模擬 nodriver Browser，記錄 stop() 呼叫且追蹤 PID"""

    def __init__(self, pid: int, connection=None):
        self._process_pid = pid
        self.connection = connection
        self.stopped = False

    def stop(self):
        self.stopped = True


def test_persist_session_cookies_in_db_converts_session_to_persistent(tmp_path):
    """_persist_session_cookies_in_db 應將 tixcraft session cookie 改為 persistent"""
    import sqlite3
    import time

    default_dir = tmp_path / "Default"
    default_dir.mkdir()
    db_path = default_dir / "Cookies"

    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE cookies ("
        "creation_utc INTEGER NOT NULL, host_key TEXT NOT NULL, "
        "top_frame_site_key TEXT NOT NULL, name TEXT NOT NULL, "
        "value TEXT NOT NULL, encrypted_value BLOB NOT NULL, "
        "path TEXT NOT NULL, expires_utc INTEGER NOT NULL, "
        "is_secure INTEGER NOT NULL, is_httponly INTEGER NOT NULL, "
        "last_access_utc INTEGER NOT NULL, has_expires INTEGER NOT NULL, "
        "is_persistent INTEGER NOT NULL, priority INTEGER NOT NULL, "
        "samesite INTEGER NOT NULL, source_scheme INTEGER NOT NULL, "
        "source_port INTEGER NOT NULL, last_update_utc INTEGER NOT NULL, "
        "source_type INTEGER NOT NULL, has_cross_site_ancestor INTEGER NOT NULL)"
    )
    # session cookie（tixcraft）
    conn.execute(
        "INSERT INTO cookies VALUES (0,'tixcraft.com','','TIXUISID','abc',X'',"
        "'/',0,1,1,0,0,0,1,0,2,443,0,0,0)"
    )
    # session cookie（tixcraft, _csrf）
    conn.execute(
        "INSERT INTO cookies VALUES (0,'tixcraft.com','','_csrf','xyz',X'',"
        "'/',0,1,1,0,0,0,1,0,2,443,0,0,0)"
    )
    # persistent cookie（tixcraft, should not change）
    conn.execute(
        "INSERT INTO cookies VALUES (0,'.tixcraft.com','','_ga','GA1',X'',"
        "'/',99999999999,1,0,0,1,1,1,0,2,443,0,0,0)"
    )
    # session cookie（non-tixcraft, should not change）
    conn.execute(
        "INSERT INTO cookies VALUES (0,'.google.com','','SID','goo',X'',"
        "'/',0,1,1,0,0,0,1,0,2,443,0,0,0)"
    )
    conn.commit()
    conn.close()

    NodriverEngine._persist_session_cookies_in_db(str(tmp_path))

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    # tixcraft session cookies 應被轉為 persistent
    cur.execute("SELECT name, is_persistent, has_expires FROM cookies WHERE host_key = 'tixcraft.com'")
    for name, persistent, has_exp in cur.fetchall():
        assert persistent == 1, f"{name} should be persistent"
        assert has_exp == 1, f"{name} should have expires"
    # non-tixcraft session cookie 不應被動
    cur.execute("SELECT is_persistent FROM cookies WHERE host_key = '.google.com'")
    assert cur.fetchone()[0] == 0
    conn.close()


@pytest.mark.asyncio
async def test_close_prefers_stop_before_force_kill(monkeypatch):
    """close() 應優先呼叫 stop()，且進程已退出時不發送 SIGKILL。"""
    engine = NodriverEngine()
    fake_browser = _FakeBrowserForClose(pid=999999, connection=None)
    engine._browser = fake_browser

    kill_signals = []
    sleep_calls = []

    def fake_kill(pid, sig):
        kill_signals.append((pid, sig))
        # stop() 後進程不存在
        raise ProcessLookupError()

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    monkeypatch.setattr("ticket_bot.browser.nodriver_engine.os.kill", fake_kill)
    monkeypatch.setattr("ticket_bot.browser.nodriver_engine.asyncio.sleep", fake_sleep)

    await engine.close()

    # 優先 stop()
    assert fake_browser.stopped
    # stop() 後應等待讓瀏覽器 flush 狀態
    assert any(s >= 0.5 for s in sleep_calls)
    # 進程不存在時不應送 SIGKILL
    assert all(sig != signal.SIGKILL for _, sig in kill_signals)
    assert engine._browser is None


async def _noop_sleep(_seconds):
    """不等待的 sleep 替身，避免 monkeypatch 遞迴"""
    return


@pytest.mark.asyncio
async def test_close_no_sigkill_when_process_exits_after_stop(monkeypatch):
    """當 stop() 後進程已退出，不應發送 SIGKILL。"""
    engine = NodriverEngine()
    conn = _FakeConnection()
    # 使用不存在的 PID 模擬「進程已退出」
    fake_browser = _FakeBrowserForClose(pid=999999, connection=conn)
    engine._browser = fake_browser

    kill_signals = []

    def fake_kill(pid, sig):
        kill_signals.append((pid, sig))
        # 模擬進程不存在
        raise ProcessLookupError()

    monkeypatch.setattr("ticket_bot.browser.nodriver_engine.os.kill", fake_kill)
    monkeypatch.setattr("ticket_bot.browser.nodriver_engine.asyncio.sleep", _noop_sleep)

    await engine.close()

    # 不應有 SIGKILL
    assert all(sig != signal.SIGKILL for _, sig in kill_signals)
    assert engine._browser is None


@pytest.mark.asyncio
async def test_close_sends_sigkill_when_process_still_alive(monkeypatch):
    """當 stop() 後進程仍存活時，應 fallback 發送 SIGKILL。"""
    engine = NodriverEngine()
    fake_browser = _FakeBrowserForClose(pid=999999, connection=None)
    engine._browser = fake_browser

    kill_signals = []

    def fake_kill(pid, sig):
        kill_signals.append((pid, sig))
        if sig == 0:
            # 模擬進程一直活著
            return
        # SIGTERM / SIGKILL 都「成功」
        return

    monkeypatch.setattr("ticket_bot.browser.nodriver_engine.os.kill", fake_kill)
    monkeypatch.setattr("ticket_bot.browser.nodriver_engine.asyncio.sleep", _noop_sleep)

    await engine.close()

    sent_sigs = [sig for _, sig in kill_signals]
    # 應先檢查進程存在(sig=0)，再最終 SIGKILL
    assert 0 in sent_sigs
    assert signal.SIGKILL in sent_sigs
