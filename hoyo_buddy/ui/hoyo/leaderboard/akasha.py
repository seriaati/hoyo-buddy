from __future__ import annotations

import itertools
import math
from typing import TYPE_CHECKING, Literal

import akasha
import discord

from hoyo_buddy.config import CONFIG
from hoyo_buddy.db import get_locale
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui import Button
from hoyo_buddy.ui.paginator import Page, PaginatorState, PaginatorView

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction, User


class AkashaLbState(PaginatorState):
    calculation_id: str
    variant: str | None
    uids: list[int]
    lb_size: int
    cursor: tuple[float, float] | None = None
    """Results of the shown page's first and last entries, where the adjacent pages start."""


class BaseAkashaLbPaginator[S: PaginatorState](PaginatorView[S]):
    def __init__(
        self,
        lb_embed: discord.Embed,
        you: akasha.Leaderboard | None,
        lb_size: int,
        state: S,
        *,
        lbs: list[akasha.Leaderboard] | None = None,
        sid: str | None = None,
        author: User,
        locale: Locale,
    ) -> None:
        self.lb_size = lb_size
        self.locale = locale
        self.lb_embed = lb_embed if you is None else self.add_you_field(lb_embed.copy(), you)

        super().__init__(
            {
                i: Page(embed=self.get_page_embed(chunked_lbs))
                for i, chunked_lbs in enumerate(itertools.batched(lbs or [], 10))
            },
            state,
            sid=sid,
            author=author,
            locale=locale,
        )
        self._max_page = math.ceil(lb_size / 10)

    @staticmethod
    def get_lb_line(lb: akasha.Leaderboard) -> str:
        profile_url = f"https://akasha.cv/profile/{lb.uid}"
        crit_rate = round(lb.stats[akasha.CharaStatType.CRIT_RATE].value * 100, 1)
        crit_dmg = round(lb.stats[akasha.CharaStatType.CRIT_DMG].value * 100, 1)
        crit_value = round(lb.crit_value, 1)
        damage = int(round(lb.calculation.result, 0))
        return f"`{lb.rank}.` [{lb.owner.nickname}]({profile_url}) - **{damage:,}** - {crit_value} CV ({crit_rate}/{crit_dmg})"

    def add_you_field(self, embed: discord.Embed, you: akasha.Leaderboard) -> discord.Embed:
        top_percent = LocaleStr(
            key="top_percent",
            percent=round(you.rank / self.lb_size * 100, 1) if self.lb_size > 0 else "?",
        ).translate(self.locale)
        you_str = LocaleStr(key="akasha_you").translate(self.locale)

        return embed.add_field(
            name=f"{you_str} ({top_percent})", value=self.get_lb_line(you), inline=False
        )

    def get_page_embed(self, lbs: Sequence[akasha.Leaderboard]) -> discord.Embed:
        return self.lb_embed.copy().add_field(
            name="---", value="\n".join(self.get_lb_line(lb) for lb in lbs), inline=False
        )


class AkashaLbPaginator(BaseAkashaLbPaginator[AkashaLbState]):
    kind = "akasha_lb"
    state_model = AkashaLbState
    stores_data = True

    def __init__(
        self,
        state: AkashaLbState,
        lb_embed: discord.Embed,
        you: akasha.Leaderboard | None,
        *,
        lb_details: str,
        author: User,
        locale: Locale,
        sid: str | None = None,
    ) -> None:
        super().__init__(lb_embed, you, state.lb_size, state, sid=sid, author=author, locale=locale)
        self.lb_details = lb_details
        self.add_item(ShowLbDetailsButton(lb_details))

        self.calculation_id = state.calculation_id
        self.variant = state.variant
        self.uids = state.uids

    @classmethod
    async def restore(
        cls, sid: str, state: AkashaLbState, i: Interaction
    ) -> AkashaLbPaginator | None:
        data = await cls.load_data(i, sid)
        if data is None:
            return None

        # The stored embed already has the you field
        lb_embed = discord.Embed.from_dict(data["embed"])
        view = cls(
            state,
            lb_embed,
            None,
            lb_details=data["details"],
            author=i.user,
            locale=await get_locale(i),
            sid=sid,
        )
        view._update_button_states()
        return view

    async def start(
        self, i: Interaction, *, followup: bool = False, ephemeral: bool = False
    ) -> None:
        await self.save_data(i, {"embed": self.lb_embed.to_dict(), "details": self.lb_details})
        await super().start(i, followup=followup, ephemeral=ephemeral)

    async def fetch_page(self, type_: Literal["next", "prev", "first", "last", "start"]) -> Page:
        cursor = self.state.cursor
        if type_ in {"first", "start"}:
            p = ""
        elif type_ == "last":
            p = "gt|-100000000"
        elif cursor is None:
            # The previous page came back empty, so there is no cursor to continue from
            return Page(embed=self.get_page_embed([]))
        elif type_ == "prev":
            p = f"gt|{cursor[0]}"
        else:
            p = f"lt|{cursor[1]}"

        async with akasha.AkashaAPI(headers={"User-Agent": CONFIG.user_agent}) as api:
            lbs = await api._fetch_leaderboards(
                calculation_id=int(self.calculation_id),
                page=self._current_page + 1,
                page_size=10,
                p=p,
                variant=self.variant,
                uids=self.uids,
                use_cache=True,
            )

        self.state.cursor = (lbs[0].calculation.result, lbs[-1].calculation.result) if lbs else None
        return Page(embed=self.get_page_embed(lbs))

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

        self._pages[self._current_page] = await self.fetch_page(type_)
        if type_ == "start":
            # start() saved the state before the first page set the cursor
            await self.save(i)
        return await super()._update_page(
            i, button, type_=type_, followup=followup, ephemeral=ephemeral
        )


class ShowLbDetailsButton(Button[AkashaLbPaginator]):
    def __init__(self, details: str) -> None:
        super().__init__(
            label=LocaleStr(key="akasha_show_details"), custom_id="akasha_lb_details", row=1
        )
        self.details = details

    async def callback(self, i: Interaction) -> None:
        await i.response.send_message(self.details, ephemeral=True)
