from __future__ import annotations

import httpx
import pytest

from ticket_bot.config import AppConfig, BrowserConfig, EventConfig
from ticket_bot.platforms.tixcraft import TixcraftBot


class FakeHttpClient:
    def __init__(self, html: str):
        self.html = html

    async def get(self, url: str):
        return httpx.Response(
            200,
            text=self.html,
            request=httpx.Request("GET", url),
        )


@pytest.mark.asyncio
async def test_select_area_http_matches_keyword_on_exact_area_link_not_following_links():
    html = """
    <html>
      <script>
        var areaUrlList = {
          "22358_2": "/ticket/ticket/26_cp/22358/2/96",
          "22358_4": "/ticket/ticket/26_cp/22358/4/98"
        };
      </script>
      <div class="zone">
        <ul>
          <li><a id="22358_2">特B站區 熱賣中</a></li>
          <li><a id="22358_4">特D站區 熱賣中</a></li>
        </ul>
      </div>
    </html>
    """
    config = AppConfig(
        browser=BrowserConfig(engine="nodriver"),
        events=[
            EventConfig(
                name="CP",
                platform="tixcraft",
                url="https://tixcraft.com/activity/game/26_cp",
                area_keyword="特D站區",
            )
        ],
    )
    bot = TixcraftBot(config, config.events[0])
    bot._http = FakeHttpClient(html)

    selected = await bot._select_area_http("https://tixcraft.com/ticket/area/26_cp/22358")

    assert selected == "https://tixcraft.com/ticket/ticket/26_cp/22358/4/98"
