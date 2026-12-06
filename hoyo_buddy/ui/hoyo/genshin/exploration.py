from __future__ import annotations

from itertools import starmap
from typing import TYPE_CHECKING

import discord
import genshin
from seria.utils import create_bullet_list

from hoyo_buddy import ui
from hoyo_buddy.db import HoyoAccount, draw_locale, get_dyk, get_locale
from hoyo_buddy.draw.main_funcs import draw_exploration_card
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.enums import Game
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.models import DrawInput

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from io import BytesIO
    from typing import Any

    from hoyo_buddy.bot import HoyoBuddy
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class ExplorationState(ui.SessionState):
    account_id: int
    dark_mode: bool
    dyk: str = ""
    exploration_id: int | None = None
    """Exploration shown, None while the card is."""


class ExplorationView(ui.SessionView[ExplorationState]):
    kind = "exploration"
    state_model = ExplorationState
    stores_data = True

    def __init__(
        self,
        account: HoyoAccount,
        *,
        dark_mode: bool,
        author: discord.User | discord.Member,
        locale: Locale,
        sid: str | None = None,
        state: ExplorationState | None = None,
    ) -> None:
        if state is None:
            state = ExplorationState(
                author_id=author.id, account_id=account.id, dark_mode=dark_mode
            )
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.account = account
        self.buffer: BytesIO | None = None

        self._genshin_user: genshin.models.PartialGenshinUserStats | None = None
        self._rows: list[list[ui.Button[ExplorationView] | ui.Select[ExplorationView]]] = []

    @classmethod
    async def restore(
        cls, sid: str, state: ExplorationState, i: Interaction
    ) -> ExplorationView | None:
        data = await cls.load_data(i, sid)
        account = await HoyoAccount.get_or_none(id=state.account_id)
        if data is None or account is None:
            return None
        await HoyoAccount.load_show_uid(account)

        view = cls(
            account,
            dark_mode=state.dark_mode,
            author=i.user,
            locale=await get_locale(i),
            sid=sid,
            state=state,
        )
        view._set_genshin_user(data)
        # The selector needs to be in the view to build an exploration's embed
        view.render(view.start_embed)
        if state.exploration_id is not None:
            selector: ExplorationSelector = view.get_item("exploration_select")
            exploration = selector._get_exploration(str(state.exploration_id))
            view.render(selector._get_exploration_embed(exploration))
        return view

    def _set_genshin_user(self, data: Mapping[str, Any]) -> None:
        self._genshin_user = genshin.models.PartialGenshinUserStats(**data)
        self._rows = [[ShowCard()], [ExplorationSelector(self.genshin_user.explorations)]]

    @property
    def start_embed(self) -> DefaultEmbed:
        return (
            DefaultEmbed(self.locale)
            .add_acc_info(self.account)
            .set_image(url="attachment://exploration.webp")
        )

    def render(self, embed: discord.Embed) -> None:
        self.clear_items()
        self.add_item(ui.EmbedContainer(embed, *starmap(ui.ActionRow, self._rows)))
        if self.state.dyk:
            self.add_item(ui.TextDisplay(self.state.dyk))

    @property
    def genshin_user(self) -> genshin.models.PartialGenshinUserStats:
        if self._genshin_user is None:
            msg = "Genshin user is not fetched yet"
            raise ValueError(msg)
        return self._genshin_user

    async def draw_exploration_card(self, bot: HoyoBuddy) -> discord.File:
        self.buffer = await draw_exploration_card(
            DrawInput(
                dark_mode=self.state.dark_mode,
                locale=draw_locale(self.locale, self.account),
                session=bot.session,
                filename="exploration.webp",
                executor=bot.executor,
                loop=bot.loop,
            ),
            self.genshin_user,
        )
        self.buffer.seek(0)
        return discord.File(self.buffer, filename="exploration.webp")

    async def start(self, i: Interaction) -> None:
        client = self.account.client
        client.set_lang(self.locale)
        data = await client.get_partial_genshin_user(self.account.uid, raw=True)
        await self.save_data(i, dict(data))
        self._set_genshin_user(data)

        file_ = await self.draw_exploration_card(i.client)
        self.state.dyk = await get_dyk(i)
        self.render(self.start_embed)
        await self.save(i)
        await i.followup.send(file=file_, view=self)

        self.message = await i.original_response()


class ShowCard(ui.Button[ExplorationView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="exploration_show_card_button_label"),
            style=discord.ButtonStyle.blurple,
            custom_id="exploration_card",
        )

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        buffer = self.view.buffer

        if buffer is None:
            file_ = await self.view.draw_exploration_card(i.client)
        else:
            buffer.seek(0)
            file_ = discord.File(buffer, filename="exploration.webp")

        self.view.state.exploration_id = None
        self.view.render(self.view.start_embed)
        await self.unset_loading_state(i, attachments=[file_])


class ExplorationSelector(ui.Select[ExplorationView]):
    def __init__(self, explorations: Sequence[genshin.models.Exploration]) -> None:
        options = [
            ui.SelectOption(label=exploration.name, value=str(exploration.id))
            for exploration in explorations
            if exploration.area_exploration_list or exploration.boss_list
        ]
        super().__init__(
            options=options,
            placeholder=LocaleStr(key="exploration_select_placeholder"),
            custom_id="exploration_select",
        )
        self.explorations = explorations

    def _get_exploration_embed(self, exploration: genshin.models.Exploration) -> DefaultEmbed:
        embed = DefaultEmbed(self.view.locale, title=exploration.name)
        if areas := exploration.area_exploration_list:
            progress_strs = [f"{a.name}: {a.explored}%" for a in areas]
            embed.add_field(
                name=LocaleStr(key="regional_exploration_degree", mi18n_game=Game.GENSHIN),
                value=create_bullet_list(progress_strs),
            )

        if bosses := exploration.boss_list:
            boss_strs = [f"{b.name}: {b.kills}" for b in bosses]
            embed.add_field(
                name=LocaleStr(key="boss_num", mi18n_game=Game.GENSHIN),
                value=create_bullet_list(boss_strs),
            )

        embed.set_thumbnail(url=exploration.icon)
        return embed

    def _get_exploration(self, value: str) -> genshin.models.Exploration:
        exploration = next((e for e in self.explorations if str(e.id) == value), None)
        if exploration is None:
            msg = f"Exploration with id {value} not found"
            raise ValueError(msg)
        return exploration

    async def callback(self, i: Interaction) -> None:
        exploration = self._get_exploration(self.values[0])
        embed = self._get_exploration_embed(exploration)
        self.view.state.exploration_id = exploration.id
        self.view.render(embed)
        await i.response.edit_message(attachments=[], view=self.view)
