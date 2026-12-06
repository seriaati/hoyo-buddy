from __future__ import annotations

from typing import TYPE_CHECKING

from discord import ButtonStyle

from hoyo_buddy.db import get_locale
from hoyo_buddy.emojis import get_relic_pos_emoji
from hoyo_buddy.exceptions import InvalidQueryError
from hoyo_buddy.hoyo.clients.yatta import YattaAPIClient
from hoyo_buddy.ui import Button, ClassicSessionView, SessionState
from hoyo_buddy.utils import ephemeral

if TYPE_CHECKING:
    from discord import Member, User

    from hoyo_buddy.embeds import DefaultEmbed
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction

RELIC_POS: tuple[str, ...] = ("neck", "head", "hand", "object", "foot", "body")


class RelicSetState(SessionState):
    relic_set_id: str


class RelicSetUI(ClassicSessionView[RelicSetState]):
    kind = "hsr_search_relic_set"
    state_model = RelicSetState

    def __init__(
        self,
        relic_set_id: str,
        *,
        author: User | Member,
        locale: Locale,
        state: RelicSetState | None = None,
        sid: str | None = None,
    ) -> None:
        state = state or RelicSetState(author_id=author.id, relic_set_id=relic_set_id)
        super().__init__(state, sid=sid, author=author, locale=locale)
        self._relic_embeds: dict[str, DefaultEmbed] = {}

    @classmethod
    async def restore(cls, sid: str, state: RelicSetState, i: Interaction) -> RelicSetUI:
        view = cls(
            state.relic_set_id, author=i.user, locale=await get_locale(i), state=state, sid=sid
        )
        await view._load()
        return view

    async def _load(self) -> None:
        try:
            relic_id = int(self.state.relic_set_id)
        except ValueError as e:
            raise InvalidQueryError from e

        async with YattaAPIClient(self.locale) as api:
            relic_set_detail = await api.fetch_relic_set_detail(relic_id)

            self._relic_embeds = {
                relic.pos: api.get_relic_embed(relic_set_detail, relic)
                for relic in relic_set_detail.relics
            }

        for pos in self._relic_embeds:
            self.add_item(RelicPosButton(pos))

    async def start(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))
        await self._load()

        embed = next(iter(self._relic_embeds.values()), None)
        await self.save(i)
        await i.edit_original_response(embed=embed, view=self)
        self.message = await i.original_response()


class RelicPosButton(Button[RelicSetUI]):
    def __init__(self, pos: str) -> None:
        super().__init__(
            style=ButtonStyle.blurple,
            emoji=get_relic_pos_emoji(pos),
            custom_id=f"relic_set_pos_{pos}",
        )
        self.pos = pos

    async def callback(self, i: Interaction) -> None:
        await i.response.edit_message(embed=self.view._relic_embeds[self.pos])
