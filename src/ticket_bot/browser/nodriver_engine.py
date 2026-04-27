"""NoDriver (undetected-chromedriver) 引擎實作"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
from typing import Any

import nodriver as uc

from ticket_bot.browser.base import BrowserEngine, ElementHandle, PageWrapper

logger = logging.getLogger(__name__)
_RETRYABLE_STARTUP_ERRORS = (
    "Failed to connect to browser",
    "Connection refused",
)
_NODRIVER_PARSE_PATCHED = False
_NODRIVER_EXTRA_INFO_METHODS = {
    "Network.requestWillBeSentExtraInfo",
    "Network.responseReceivedExtraInfo",
}
DESTRUCTIVE_CONFIRM_RE = re.compile(
    r"(刪除|取消|整筆訂單|所有票券|delete|cancel|remove)",
    re.IGNORECASE,
)


def _raw_cdp_command(method: str, params: dict[str, Any] | None = None):
    result = yield {"method": method, "params": params or {}}
    return result


def _cookie_matches_host(cookie_domain: str, host: str) -> bool:
    if not cookie_domain or not host:
        return True
    domain = cookie_domain.lower().lstrip(".")
    hostname = host.lower().lstrip(".")
    return (
        hostname == domain
        or hostname.endswith(f".{domain}")
        or domain.endswith(f".{hostname}")
    )


def _coerce_cdp_cookie(cookie: Any) -> dict | None:
    if isinstance(cookie, dict):
        name = cookie.get("name")
        value = cookie.get("value")
        domain = cookie.get("domain", "")
        path = cookie.get("path", "/")
        http_only = bool(cookie.get("httpOnly", cookie.get("http_only", False)))
        secure = bool(cookie.get("secure", False))
    else:
        name = getattr(cookie, "name", "")
        value = getattr(cookie, "value", "")
        domain = getattr(cookie, "domain", "")
        path = getattr(cookie, "path", "/")
        http_only = bool(getattr(cookie, "http_only", getattr(cookie, "httpOnly", False)))
        secure = bool(getattr(cookie, "secure", False))

    if not name or value is None:
        return None
    return {
        "name": str(name),
        "value": str(value),
        "domain": str(domain),
        "path": str(path or "/"),
        "httpOnly": http_only,
        "secure": secure,
    }


def _patch_nodriver_cdp_parse_noise() -> None:
    """Silence known nodriver CDP schema mismatch noise on Chromium newer fields.

    Newer Chromium builds may include fields such as `sameParty` and
    `privateNetworkRequestPolicy` in `Network.*ExtraInfo` events. Older nodriver
    event models can raise `KeyError` during parsing, which then dumps very large
    raw event payloads (including cookie/header blobs) into logs.
    """
    global _NODRIVER_PARSE_PATCHED
    if _NODRIVER_PARSE_PATCHED:
        return
    try:
        import nodriver.cdp.util as cdp_util
    except Exception:
        return

    original_parse = getattr(cdp_util, "parse_json_event", None)
    if not callable(original_parse):
        return
    if getattr(original_parse, "__ticket_bot_patched__", False):
        _NODRIVER_PARSE_PATCHED = True
        return

    def _safe_parse_json_event(message: dict[str, Any]) -> Any:
        method = ""
        if isinstance(message, dict):
            method = str(message.get("method", ""))
        try:
            return original_parse(message)
        except KeyError:
            if method in _NODRIVER_EXTRA_INFO_METHODS:
                return None
            raise

    setattr(_safe_parse_json_event, "__ticket_bot_patched__", True)
    cdp_util.parse_json_event = _safe_parse_json_event
    _NODRIVER_PARSE_PATCHED = True

# ── 反偵測 stealth 腳本 ──────────────────────────────────────
STEALTH_JS = """
(() => {
    // 1. 隱藏 webdriver 屬性
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });

    // 2. 偽造 plugins（正常瀏覽器有 plugin）
    Object.defineProperty(navigator, 'plugins', {
        get: () => [
            { name: 'Chrome PDF Plugin', filename: 'internal-pdf-viewer' },
            { name: 'Chrome PDF Viewer', filename: 'mhjfbmdgcfjbbpaeojofohoefgiehjai' },
            { name: 'Native Client', filename: 'internal-nacl-plugin' },
        ],
    });

    // 3. 偽造 languages
    Object.defineProperty(navigator, 'languages', { get: () => ['zh-TW', 'zh', 'en-US', 'en'] });

    // 4. 隱藏 chrome.runtime（CDP 痕跡）
    if (window.chrome) {
        window.chrome.runtime = undefined;
    }

    // 5. 修正 permissions API（headless 特徵）
    const origQuery = window.navigator.permissions?.query?.bind(window.navigator.permissions);
    if (origQuery) {
        window.navigator.permissions.query = (params) => {
            if (params.name === 'notifications') {
                return Promise.resolve({ state: Notification.permission });
            }
            return origQuery(params);
        };
    }

    // 6. 隱藏 automation 相關屬性
    delete window.cdc_adoQpoasnfa76pfcZLmcfl_Array;
    delete window.cdc_adoQpoasnfa76pfcZLmcfl_Promise;
    delete window.cdc_adoQpoasnfa76pfcZLmcfl_Symbol;

    // 7. WebGL vendor/renderer 正常化（避免 headless 特徵）
    const getParameter = WebGLRenderingContext.prototype.getParameter;
    WebGLRenderingContext.prototype.getParameter = function(param) {
        if (param === 37445) return 'Intel Inc.';
        if (param === 37446) return 'Intel Iris OpenGL Engine';
        return getParameter.call(this, param);
    };
})();
"""


class NodriverElement(ElementHandle):
    """NoDriver 元素封裝"""

    def __init__(self, element):
        self._el = element

    async def click(self) -> None:
        await self._el.click()

    async def send_keys(self, text: str) -> None:
        import asyncio
        # 模擬人類打字，逐字輸入並加入隨機延遲
        for char in text:
            await self._el.send_keys(char)
            await asyncio.sleep(random.uniform(0.05, 0.15))

    async def query_selector(self, selector: str) -> ElementHandle | None:
        child = await self._el.query_selector(selector)
        return NodriverElement(child) if child else None

    @property
    def text(self) -> str:
        return self._el.text or ""


class NodriverPage(PageWrapper):
    """NoDriver 頁面封裝"""

    def __init__(self, page):
        self._page = page
        self._dialog_messages: list[str] = []
        self._setup_dialog_handler()

    def _setup_dialog_handler(self):
        """自動接受 JavaScript alert/confirm/prompt 對話框，避免阻塞"""
        import nodriver.cdp.page as cdp_page

        async def _on_dialog(event: cdp_page.JavascriptDialogOpening):
            msg = event.message or ""
            self._dialog_messages.append(msg)
            logger.info("自動關閉 JS 對話框 [%s]: %s", event.type_.value, msg[:80])
            try:
                handle_dialog = getattr(
                    cdp_page,
                    "handle_java_script_dialog",
                    getattr(cdp_page, "handle_javascript_dialog", None),
                )
                if not handle_dialog:
                    logger.warning("nodriver CDP 缺少 handleJavaScriptDialog 指令，無法自動關閉對話框")
                    return
                dialog_type = str(getattr(event.type_, "value", event.type_)).lower()
                accept = not (
                    dialog_type == "confirm" and DESTRUCTIVE_CONFIRM_RE.search(msg)
                )
                if not accept:
                    logger.warning("偵測到破壞性 confirm，已選擇取消: %s", msg[:80])
                await self._page.send(handle_dialog(accept=accept))
            except Exception as e:
                logger.debug("關閉對話框失敗: %s", e)

        self._page.add_handler(cdp_page.JavascriptDialogOpening, _on_dialog)

    async def goto(self, url: str) -> None:
        timeout_sec = float(os.getenv("NODRIVER_GOTO_TIMEOUT", "12"))
        try:
            await asyncio.wait_for(self._page.get(url), timeout=timeout_sec)
        except asyncio.TimeoutError:
            logger.warning("NoDriver 導航逾時 (%.1fs): %s，改為繼續後續流程", timeout_sec, url)

    async def current_url(self) -> str:
        result = await self.evaluate("window.location.href")
        return str(result)

    async def select(self, selector: str) -> ElementHandle | None:
        el = await self._page.select(selector)
        return NodriverElement(el) if el else None

    async def select_all(self, selector: str) -> list[ElementHandle]:
        elements = await self._page.select_all(selector)
        return [NodriverElement(el) for el in elements]

    async def evaluate(self, expression: str) -> Any:
        # nodriver 的 deep serialization 對複雜物件不可靠，
        # 用 JSON.stringify 在 JS 端序列化，Python 端反序列化
        # 對 void 操作（如 location.reload()）用 try-catch 避免錯誤
        wrapped = f"""
            (() => {{
                try {{
                    const __r = ({expression});
                    return JSON.stringify(__r === undefined ? null : __r);
                }} catch(e) {{
                    return null;
                }}
            }})()
        """
        try:
            raw = await self._page.evaluate(wrapped, return_by_value=True)
        except Exception:
            return None
        if isinstance(raw, str):
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                return raw
        # 如果 raw 還是 RemoteObject，嘗試取 .value
        val = getattr(raw, "value", raw)
        if isinstance(val, str):
            try:
                return json.loads(val)
            except (json.JSONDecodeError, TypeError):
                return val
        return val

    async def sleep(self, seconds: float) -> None:
        await self._page.sleep(seconds)

    async def get_cookies_string(self) -> str:
        result = await self.evaluate("document.cookie")
        return str(result)

    async def get_all_cookies(self) -> list[dict]:
        host = await self.evaluate("location.hostname") or "tixcraft.com"
        try:
            result = await self._page.send(_raw_cdp_command("Network.getAllCookies"))
            raw_cookies = result.get("cookies", []) if isinstance(result, dict) else result
            cookies = []
            for raw_cookie in raw_cookies or []:
                cookie = _coerce_cdp_cookie(raw_cookie)
                if cookie and _cookie_matches_host(cookie.get("domain", ""), str(host)):
                    cookies.append(cookie)
            if cookies:
                http_only_count = sum(1 for cookie in cookies if cookie.get("httpOnly"))
                logger.info(
                    "CDP cookie 讀取完成 (%d 個，HttpOnly %d 個)",
                    len(cookies),
                    http_only_count,
                )
                return cookies
        except Exception as e:
            logger.debug("CDP cookie 讀取失敗，改用 document.cookie fallback: %s", e)

        # fallback: document.cookie 不含 HttpOnly，但至少保留非 HttpOnly cookies。
        pairs = await self.evaluate("""
            (() => {
                const raw = document.cookie || '';
                if (!raw.trim()) return [];
                return raw.split(';').map(s => {
                    const idx = s.indexOf('=');
                    if (idx < 0) return null;
                    const name = s.slice(0, idx).trim();
                    const value = s.slice(idx + 1).trim();
                    if (!name) return null;
                    return { name, value };
                }).filter(Boolean);
            })()
        """)
        is_https = bool(await self.evaluate("location.protocol === 'https:'"))
        if not isinstance(pairs, list):
            return []
        return [
            {
                "name": str(item.get("name", "")),
                "value": str(item.get("value", "")),
                "domain": str(host),
                "path": "/",
                "httpOnly": False,
                "secure": is_https,
            }
            for item in pairs
            if isinstance(item, dict) and item.get("name")
        ]

    async def set_cookies(self, cookies: list[dict]) -> None:
        """透過 CDP Network.setCookie 設定 cookies"""
        import nodriver.cdp.network as cdp_net
        success_count = 0
        for c in cookies:
            params = {
                "name": c["name"],
                "value": c["value"],
            }
            if c.get("url"):
                params["url"] = c["url"]
            elif c.get("domain"):
                params["domain"] = c["domain"]
                params["path"] = c.get("path", "/")
                params["secure"] = c.get("secure")
                params["http_only"] = c.get("httpOnly")
            else:
                params["url"] = "https://tixcraft.com"
            try:
                await self._page.send(cdp_net.set_cookie(
                    **{k: v for k, v in params.items() if v is not None}
                ))
                success_count += 1
            except Exception as e:
                logger.warning("設定 cookie 失敗 [%s]: %s", c.get("name", "?"), e)
        if cookies:
            logger.info("已同步 %d/%d 個 cookies 至瀏覽器", success_count, len(cookies))

    async def block_urls(self, patterns: list[str]) -> None:
        """透過 CDP Network.setBlockedURLs 封鎖追蹤/廣告資源"""
        # NOTE:
        # 新版 Chromium 網路事件欄位（如 sameParty / privateNetworkRequestPolicy）
        # 目前會讓 nodriver 的事件解析大量噴錯並造成流程卡頓。
        # 先暫時停用 URL blocking，優先確保搶票主流程可用。
        if patterns:
            logger.info("略過封鎖追蹤資源（nodriver CDP schema 相容性問題）")

    def on_response_callback(self, url_pattern: str, callback: callable) -> None:
        import re
        import asyncio
        import nodriver.cdp.network as cdp_net
        regex = re.compile(url_pattern)

        async def _response_handler(event: cdp_net.ResponseReceived):
            if regex.search(event.response.url):
                try:
                    # Nodriver 獲取 body 需要另發一個 CDP 指令
                    body_info = await self._page.send(
                        cdp_net.get_response_body(request_id=event.request_id)
                    )

                    body_data = body_info[0]
                    is_base64 = body_info[1]

                    if is_base64:
                        import base64
                        data = base64.b64decode(body_data)
                    else:
                        data = body_data.encode('utf-8')

                    # 背景執行 callback 避免阻塞 CDP 事件迴圈
                    asyncio.create_task(asyncio.to_thread(callback, data))
                except Exception as e:
                    logger.debug(f"CDP intercept response error: {e}")

        self._page.add_handler(cdp_net.ResponseReceived, _response_handler)

    def on_response_event(self, url_pattern: str, callback: callable) -> None:
        import re
        import asyncio
        import nodriver.cdp.network as cdp_net

        regex = re.compile(url_pattern)

        async def _response_handler(event: cdp_net.ResponseReceived):
            if regex.search(event.response.url):
                try:
                    payload = {
                        "url": event.response.url,
                        "status_code": event.response.status,
                        "headers": event.response.headers_text or event.response.headers,
                        "remote_ip": event.response.remote_ip_address or "",
                        "protocol": event.response.protocol or "",
                    }
                    asyncio.create_task(asyncio.to_thread(callback, payload))
                except Exception as e:
                    logger.debug("CDP intercept response event error: %s", e)

        self._page.add_handler(cdp_net.ResponseReceived, _response_handler)

    async def handle_cloudflare(self, timeout: float = 15.0) -> bool:
        """偵測並通過 Cloudflare Turnstile 挑戰

        使用 NoDriver 內建的 verify_cf() — 透過模板匹配找到
        Cloudflare checkbox 位置，模擬滑鼠點擊。
        """
        try:
            # 先檢查是否有 CF 挑戰
            has_cf = await self.evaluate("""
                (() => {
                    const text = document.body?.innerText || '';
                    const hasCfText = /verify you are human|checking your browser|請確認您是真人|正在執行安全驗證|請啟用 javascript (?:and|與) cookies? 以繼續/i.test(text);
                    const hasCfFrame = !!document.querySelector('iframe[src*="challenges.cloudflare.com"]');
                    return hasCfText || hasCfFrame;
                })()
            """)
            if not has_cf:
                return True  # 無 CF 挑戰

            logger.info("偵測到 Cloudflare 挑戰，嘗試通過...")

            # 使用 NoDriver 內建模板匹配 + 點擊
            await self._page.verify_cf()

            # 等待挑戰完成（URL 改變或 CF 元素消失）
            elapsed = 0.0
            while elapsed < timeout:
                await asyncio.sleep(1.0)
                elapsed += 1.0
                still_cf = await self.evaluate("""
                    (() => {
                        const text = document.body?.innerText || '';
                        return /verify you are human|checking your browser|請確認您是真人|正在執行安全驗證|安全驗證/i.test(text);
                    })()
                """)
                if not still_cf:
                    logger.info("Cloudflare 挑戰已通過")
                    return True

            logger.warning("Cloudflare 挑戰等待逾時 (%.0fs)", timeout)
            return False

        except Exception as e:
            logger.warning("Cloudflare 處理失敗: %s", e)
            # Fallback: 嘗試 CDP DOM 穿透找 checkbox
            return await self._cf_fallback_cdp()

    async def _cf_fallback_cdp(self) -> bool:
        """Fallback: 用 CDP DOM pierce 穿透 shadow DOM 找 Cloudflare checkbox"""
        try:
            import nodriver.cdp.dom as cdp_dom

            # 取得完整 DOM（含 shadow root 和 iframe）
            doc = await self._page.send(cdp_dom.get_document(depth=-1, pierce=True))

            # 遞迴搜尋 challenges.cloudflare.com iframe 中的 checkbox
            def find_cf_checkbox(node, depth=0):
                """遞迴搜尋 CF checkbox node"""
                if depth > 20:
                    return None
                attrs = node.attributes or []
                # 找 input[type=checkbox] 或帶有 cf-turnstile 相關屬性的元素
                attr_dict = {}
                for i in range(0, len(attrs) - 1, 2):
                    attr_dict[attrs[i]] = attrs[i + 1]

                if node.node_name.lower() == "input" and attr_dict.get("type") == "checkbox":
                    return node.node_id

                # 搜尋子節點
                children = node.children or []
                if node.shadow_roots:
                    children = list(children) + list(node.shadow_roots)
                if node.content_document:
                    children = list(children) + [node.content_document]

                for child in children:
                    result = find_cf_checkbox(child, depth + 1)
                    if result:
                        return result
                return None

            checkbox_id = find_cf_checkbox(doc)
            if checkbox_id:
                # 取得座標並點擊
                box = await self._page.send(cdp_dom.get_box_model(node_id=checkbox_id))
                if box and box.content:
                    # content quad: [x1,y1, x2,y2, x3,y3, x4,y4]
                    points = box.content
                    cx = (points[0] + points[4]) / 2
                    cy = (points[1] + points[5]) / 2
                    await self._page.mouse_click(cx, cy)
                    logger.info("CDP fallback: 已點擊 CF checkbox (%d, %d)", cx, cy)
                    await asyncio.sleep(3)
                    return True

            logger.warning("CDP fallback: 找不到 CF checkbox")
            return False
        except Exception as e:
            logger.warning("CDP fallback 失敗: %s", e)
            return False

    async def screenshot(self) -> bytes:
        """截圖回傳 PNG bytes"""
        try:
            return await self._page.get_screenshot()
        except Exception:
            return b""


class NodriverEngine(BrowserEngine):
    """NoDriver 瀏覽器引擎"""

    def __init__(self):
        self._browser: uc.Browser | None = None
        self._user_data_dir: str = ""

    @staticmethod
    def _cleanup_profile_locks(user_data_dir: str) -> None:
        if not user_data_dir:
            return
        import pathlib

        for lock in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            lock_file = pathlib.Path(user_data_dir) / lock
            if lock_file.exists() or lock_file.is_symlink():
                lock_file.unlink(missing_ok=True)
                logger.debug("已清理殘留 lock: %s", lock_file)

    @staticmethod
    def _force_session_restore(user_data_dir: str) -> None:
        """讓 Chrome 恢復 session cookie（TIXUISID 等）。

        tixcraft 的登入 cookie 是 session cookie，瀏覽器正常關閉後會被清除。
        將 exit_type 設為 Crashed，Chrome 會認為上次非正常關閉而保留 session cookie。
        """
        if not user_data_dir:
            return
        import pathlib
        prefs_path = pathlib.Path(user_data_dir) / "Default" / "Preferences"
        if not prefs_path.exists():
            return
        try:
            prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
            prefs.setdefault("profile", {})["exit_type"] = "Crashed"
            prefs["profile"]["exited_cleanly"] = False
            prefs_path.write_text(json.dumps(prefs), encoding="utf-8")
            logger.debug("已設定 session restore（保留 session cookie）")
        except Exception as e:
            logger.debug("設定 session restore 失敗: %s", e)

    @staticmethod
    def _is_retryable_start_error(err: Exception) -> bool:
        text = str(err)
        return any(token in text for token in _RETRYABLE_STARTUP_ERRORS)

    async def launch(
        self,
        *,
        headless: bool = False,
        user_data_dir: str = "",
        executable_path: str = "",
        lang: str = "zh-TW",
        proxy_server: str = "",
        extra_args: list[str] | None = None,
    ) -> None:
        import platform
        _patch_nodriver_cdp_parse_noise()
        browser_args = list(extra_args or [])
        browser_args.extend([
            "--disable-blink-features=AutomationControlled",
            "--disable-features=AutomationControlled",
            "--disable-hang-monitor",           # 避免「頁面無回應」彈窗
            "--disable-popup-blocking",          # 允許彈窗（搶票可能用到）
            "--disable-prompt-on-repost",        # 避免 POST 重新提交確認
            "--disable-background-networking",   # 減少背景流量特徵
            "--disable-client-side-phishing-detection",
            "--disable-default-apps",
            "--no-default-browser-check",
            "--window-size=1440,900",            # 正常桌面解析度
        ])
        # Linux 雲端環境需要額外參數
        if platform.system() == "Linux":
            browser_args.extend([
                "--no-sandbox",
                "--disable-dev-shm-usage",   # /dev/shm 太小會 crash
                "--disable-gpu",              # headless 不需要 GPU
            ])
        if proxy_server:
            browser_args.append(f"--proxy-server={proxy_server}")

        kwargs: dict[str, Any] = dict(
            headless=headless,
            browser_args=browser_args,
            lang=lang,
            no_sandbox=True,
        )
        if user_data_dir:
            kwargs["user_data_dir"] = user_data_dir
        if executable_path:
            kwargs["browser_executable_path"] = executable_path

        max_attempts = max(1, int(os.getenv("BROWSER_NODRIVER_START_RETRIES", "3")))
        for attempt in range(1, max_attempts + 1):
            self._cleanup_profile_locks(user_data_dir)
            self._force_session_restore(user_data_dir)
            try:
                self._browser = await uc.start(**kwargs)
                self._user_data_dir = user_data_dir
                break
            except FileNotFoundError:
                raise FileNotFoundError(
                    "找不到 Chrome/Chromium。請安裝 Chrome 或在 config.yaml 設定 "
                    "browser.executable_path 指向瀏覽器執行檔路徑。\n"
                    "macOS: brew install --cask google-chrome"
                )
            except Exception as e:
                if self._browser:
                    try:
                        self._browser.stop()
                    except Exception:
                        pass
                    self._browser = None

                retryable = self._is_retryable_start_error(e)
                if (not retryable) or attempt >= max_attempts:
                    raise RuntimeError(f"瀏覽器啟動失敗：{e}") from e

                delay = float(attempt)
                logger.warning(
                    "NoDriver 啟動連線失敗，%.1f 秒後重試 (%d/%d)",
                    delay,
                    attempt,
                    max_attempts,
                )
                await asyncio.sleep(delay)
        logger.info("NoDriver 瀏覽器啟動完成")

    async def new_page(self, url: str = "") -> PageWrapper:
        if not self._browser:
            raise RuntimeError("瀏覽器尚未啟動，請先呼叫 launch()")
        page = await self._browser.get(url or "about:blank")
        # 注入反偵測腳本
        await self._inject_stealth(page)
        return NodriverPage(page)

    async def _inject_stealth(self, page) -> None:
        """注入 stealth JS，降低被偵測為機器人的機率"""
        try:
            import nodriver.cdp.page as cdp_page
            await page.send(cdp_page.add_script_to_evaluate_on_new_document(source=STEALTH_JS))
            # 也立即在當前頁面執行一次
            await page.evaluate(STEALTH_JS, return_by_value=True)
        except Exception as e:
            logger.debug("stealth 注入失敗: %s", e)

    @staticmethod
    def _persist_session_cookies_in_db(user_data_dir: str) -> None:
        """在瀏覽器關閉後，直接修改 Cookies SQLite DB，
        將 tixcraft session cookie 轉為 persistent cookie。

        tixcraft 登入 cookie（TIXUISID、_csrf 等）是 session cookie，
        Chrome 正常關閉時會從 DB 刪除。這裡在 Chrome 退出後直接改 DB，
        設定 is_persistent=1 + expires_utc（30 天後），下次啟動不會被清。
        """
        if not user_data_dir:
            return
        import pathlib
        import sqlite3
        import time

        cookies_path = pathlib.Path(user_data_dir) / "Default" / "Cookies"
        if not cookies_path.exists():
            return
        try:
            # Chrome epoch: microseconds since 1601-01-01
            # = (unix_timestamp + 11644473600) * 1_000_000
            future_unix = time.time() + 30 * 24 * 3600
            chrome_expires = int((future_unix + 11644473600) * 1_000_000)

            conn = sqlite3.connect(str(cookies_path))
            cur = conn.cursor()
            cur.execute(
                "UPDATE cookies "
                "SET is_persistent = 1, has_expires = 1, expires_utc = ? "
                "WHERE host_key LIKE '%tixcraft%' AND is_persistent = 0",
                (chrome_expires,),
            )
            updated = cur.rowcount
            conn.commit()
            conn.close()
            if updated:
                logger.info("已將 %d 個 tixcraft session cookie 轉為 persistent（SQLite 直改）", updated)
        except Exception as e:
            logger.warning("直改 Cookies DB 失敗: %s", e)

    async def close(self) -> None:
        if self._browser:
            pid = getattr(self._browser, '_process_pid', None)
            # 壓掉 nodriver 背景任務在 Chrome 退出後拋出的 ConnectionRefusedError
            loop = asyncio.get_event_loop()
            _orig_handler = loop.get_exception_handler()

            def _suppress_conn_refused(loop, context):
                exc = context.get("exception")
                if isinstance(exc, (ConnectionRefusedError, OSError)):
                    return  # 靜默忽略
                if _orig_handler:
                    _orig_handler(loop, context)
                else:
                    loop.default_exception_handler(context)

            loop.set_exception_handler(_suppress_conn_refused)
            # 優先優雅關閉，讓最新登入狀態有機會 flush 到磁碟。
            graceful_closed = False
            try:
                self._browser.stop()
                graceful_closed = True
                await asyncio.sleep(0.5)
            except Exception as e:
                logger.debug("NoDriver stop() 失敗，改走強制關閉: %s", e)

            # 如果進程仍存活，最後才 fallback 到 SIGKILL，避免殭屍程序。
            if pid:
                import signal
                try:
                    os.kill(pid, 0)  # 確認進程是否仍存在
                except (OSError, ProcessLookupError):
                    pid = None
                if pid:
                    try:
                        os.kill(pid, signal.SIGKILL)
                        logger.debug("NoDriver stop 後進程仍存活，已強制終止 PID %d", pid)
                        await asyncio.sleep(0.3)
                    except (OSError, ProcessLookupError):
                        pass
            self._browser = None
            # Chrome 已退出，現在安全地修改磁碟狀態：
            # 1. 優雅關閉失敗時，仍保留 crash-restore fallback。
            if not graceful_closed:
                self._force_session_restore(self._user_data_dir)
            # 2. 將 session cookie（is_persistent=0）直接改為 persistent（30 天），
            #    讓下次正常啟動也能載入，不依賴 crash restore。
            self._persist_session_cookies_in_db(self._user_data_dir)
            # 還原原始 exception handler
            loop.set_exception_handler(_orig_handler)
            logger.info("NoDriver 瀏覽器已關閉")
