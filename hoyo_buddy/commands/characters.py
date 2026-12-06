from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

import hb_data

from hoyo_buddy.db.utils import get_locale
from hoyo_buddy.enums import Game
from hoyo_buddy.hoyo.clients.ambr import AmbrAPIClient
from hoyo_buddy.hoyo.clients.yatta import YattaAPIClient
from hoyo_buddy.ui.hoyo.characters import CharactersView

if TYPE_CHECKING:
    from hoyo_buddy.db import HoyoAccount, Settings
    from hoyo_buddy.types import Interaction


class CharactersCommand:
    def __init__(self, account: HoyoAccount, settings: Settings) -> None:
        self.account = account
        self.settings = settings

        self.element_char_counts: defaultdict[str, int] = defaultdict(int)
        self.path_char_counts: defaultdict[str, int] = defaultdict(int)

    async def run_gi(self) -> None:
        async with AmbrAPIClient() as client:
            self.element_char_counts = defaultdict(int, await client.fetch_element_char_counts())
            self.element_char_counts["none"] = 1

    async def run_hsr(self) -> None:
        async with YattaAPIClient() as client:
            self.element_char_counts = defaultdict(int, await client.fetch_element_char_counts())
            self.path_char_counts = defaultdict(int, await client.fetch_path_char_counts())

    async def run_zzz(self) -> None:
        element_char_counts: defaultdict[str, int] = defaultdict(int)

        async with hb_data.ZZZClient() as client:
            agents = client.get_characters()
            for agent in agents:
                element_char_counts[agent.element.name.lower()] += 1

        self.element_char_counts = defaultdict(int, element_char_counts)

    async def run(self, i: Interaction) -> None:
        account, settings = self.account, self.settings
        game = account.game
        locale = await get_locale(i)

        if game is Game.GENSHIN:
            await self.run_gi()
        elif game is Game.STARRAIL:
            await self.run_hsr()
        elif game is Game.ZZZ:
            await self.run_zzz()

        view = CharactersView(
            account,
            self.element_char_counts,
            self.path_char_counts,
            author=i.user,
            locale=locale,
            draw_input=CharactersView.make_draw_input(i, account, settings, locale),
        )
        await view.start(i)
