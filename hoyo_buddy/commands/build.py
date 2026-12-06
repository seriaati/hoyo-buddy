from __future__ import annotations

from typing import TYPE_CHECKING

from hoyo_buddy.db import Settings
from hoyo_buddy.db.utils import get_locale
from hoyo_buddy.enums import Game
from hoyo_buddy.ui.hoyo.genshin.build import GIBuildState, GIBuildView
from hoyo_buddy.ui.hoyo.zzz.build import ZZZBuildState, ZZZBuildView, get_guides
from hoyo_buddy.utils import ephemeral

if TYPE_CHECKING:
    from hoyo_buddy.types import Interaction


class BuildCommand:
    def __init__(self, game: Game, character_id: str) -> None:
        self.game = game
        self.character_id = character_id

    async def run_gi(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))

        settings = await Settings.get(user_id=i.user.id)
        locale = await get_locale(i)

        state = GIBuildState(
            author_id=i.user.id, character_id=self.character_id, dark_mode=settings.dark_mode
        )
        view = await GIBuildView.create(state, author=i.user, locale=locale)
        await view.start(i)

    async def run_hsr(self, i: Interaction) -> None:
        pass

    async def run_zzz(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))

        locale = await get_locale(i)
        guide = get_guides(i.client).get(self.character_id)
        if guide is None:
            await i.followup.send("Build guide not found.", ephemeral=ephemeral(i))
            return

        state = ZZZBuildState(author_id=i.user.id, character_id=self.character_id)
        view = ZZZBuildView(guide, state, author=i.user, locale=locale)
        await view.start(i)

    async def run(self, i: Interaction) -> None:
        if self.game is Game.GENSHIN:
            await self.run_gi(i)
        elif self.game is Game.STARRAIL:
            await self.run_hsr(i)
        elif self.game is Game.ZZZ:
            await self.run_zzz(i)
