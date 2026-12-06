from __future__ import annotations

import math
from typing import TYPE_CHECKING, Literal

from hoyo_buddy.db import Leaderboard, get_locale
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.enums import Game, LeaderboardType
from hoyo_buddy.hoyo.clients.ambr import AmbrAPIClient
from hoyo_buddy.icons import get_game_icon
from hoyo_buddy.l10n import EnumStr, LocaleStr
from hoyo_buddy.ui import Page, PaginatorState, PaginatorView
from hoyo_buddy.utils import blur_uid

if TYPE_CHECKING:
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction, User
    from hoyo_buddy.ui import Button


class LbState(PaginatorState):
    game: Game
    lb_type: LeaderboardType
    uid: int
    lb_size: int
    order: Literal["ASC", "DESC"]


class LbPaginator(PaginatorView[LbState]):
    kind = "leaderboard"
    state_model = LbState

    def __init__(
        self,
        state: LbState,
        you: Leaderboard | None,
        *,
        character_names: dict[str, str],
        author: User,
        locale: Locale,
        sid: str | None = None,
    ) -> None:
        super().__init__({}, state, sid=sid, author=author, locale=locale)

        self.lb_embed = (
            DefaultEmbed(locale, title=EnumStr(state.lb_type))
            .set_author(name=EnumStr(state.game), icon_url=get_game_icon(state.game))
            .set_footer(text=LocaleStr(key="akasha_total_entries", total=state.lb_size))
        )
        self.you = you
        self.lb_size = state.lb_size
        self.order = state.order
        self.character_names = character_names

        self.game = state.game
        self.lb_type = state.lb_type

        self.lbs: list[Leaderboard] = []
        self._max_page = math.ceil(state.lb_size / 10)

    @staticmethod
    async def fetch_character_names(lb_type: LeaderboardType, locale: Locale) -> dict[str, str]:
        if lb_type not in {LeaderboardType.ABYSS_DMG, LeaderboardType.THEATER_DMG}:
            return {}

        async with AmbrAPIClient(locale) as api:
            characters = await api.fetch_characters()
        return {char.id: char.name for char in characters}

    @classmethod
    async def restore(cls, sid: str, state: LbState, i: Interaction) -> LbPaginator:
        locale = await get_locale(i)
        you = await Leaderboard.get_or_none(type=state.lb_type, game=state.game, uid=state.uid)
        view = cls(
            state,
            you,
            character_names=await cls.fetch_character_names(state.lb_type, locale),
            author=i.user,
            locale=locale,
            sid=sid,
        )
        view._update_button_states()
        return view

    def get_lb_line(self, lb: Leaderboard) -> str:
        value = f"{int(lb.value):,}"

        if self.character_names:
            id_ = lb.extra_info.get("id", "")
            name = self.character_names.get(str(id_), "???")
            name = f" {name} "
        else:
            name = ""

        return f"{lb.rank}. {lb.username} ({blur_uid(lb.uid, arterisk='x')}) - {name}**{value}**"

    def get_page_embed(self, lbs: list[Leaderboard]) -> DefaultEmbed:
        embed = self.lb_embed.copy()

        if self.you is not None:
            top_percent = LocaleStr(
                key="top_percent", percent=round(self.you.rank / self.lb_size * 100, 1)
            ).translate(self.locale)
            you_str = LocaleStr(key="akasha_you").translate(self.locale)

            embed.add_field(
                name=f"{you_str} ({top_percent})", value=self.get_lb_line(self.you), inline=False
            )

        return embed.add_field(
            name="---", value="\n".join(self.get_lb_line(lb) for lb in lbs), inline=False
        )

    async def fetch_page(self) -> Page:
        self.lbs = (
            await Leaderboard.filter(game=self.game, type=self.lb_type)
            .order_by(f"{'rank' if self.order == 'DESC' else '-rank'}")
            .limit(10)
            .offset(self._current_page * 10)
        )
        return Page(embed=self.get_page_embed(self.lbs))

    async def _update_page(
        self,
        i: Interaction,
        button: Button[PaginatorView] | None,
        *,
        type_: Literal["next", "prev", "first", "last", "start"],
        followup: bool = False,
        ephemeral: bool = False,
    ) -> None:
        if not i.response.is_done():
            await i.response.defer(ephemeral=ephemeral)

        self._pages[self._current_page] = await self.fetch_page()
        return await super()._update_page(
            i, button, type_=type_, followup=followup, ephemeral=ephemeral
        )
