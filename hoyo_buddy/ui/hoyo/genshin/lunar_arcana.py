from __future__ import annotations

from typing import TYPE_CHECKING, Any

import discord
import genshin

from hoyo_buddy import ui
from hoyo_buddy.constants import LUNAR_ARCANA_LOCKED_CARD_URL
from hoyo_buddy.db import HoyoAccount, draw_locale, get_locale
from hoyo_buddy.draw.funcs.hoyo.genshin.lunar_arcana import LUNAR_ARCANA_NUMERALS
from hoyo_buddy.draw.main_funcs import draw_lunar_arcana_card
from hoyo_buddy.emojis import BACK
from hoyo_buddy.enums import Game
from hoyo_buddy.exceptions import FeatureNotImplementedError
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.models import DrawInput

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction

OVERVIEW_FILENAME = "lunar_arcana.png"


def _numeral(index: int) -> str:
    return LUNAR_ARCANA_NUMERALS[index] if index < len(LUNAR_ARCANA_NUMERALS) else ""


class LunarArcanaState(ui.SessionState):
    account_id: int
    overview_url: str = f"attachment://{OVERVIEW_FILENAME}"
    card_index: int | None = None
    """Card shown, None while the overview is."""


class LunarArcanaView(ui.SessionView[LunarArcanaState]):
    kind = "lunar_arcana"
    state_model = LunarArcanaState
    stores_data = True

    def __init__(
        self,
        account: HoyoAccount,
        *,
        author: discord.User | discord.Member,
        locale: Locale,
        sid: str | None = None,
        state: LunarArcanaState | None = None,
    ) -> None:
        if state is None:
            state = LunarArcanaState(author_id=author.id, account_id=account.id)
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.account = account
        self._collection: genshin.models.LunarArcanaCollection | None = None

    @classmethod
    async def restore(
        cls, sid: str, state: LunarArcanaState, i: Interaction
    ) -> LunarArcanaView | None:
        data = await cls.load_data(i, sid)
        account = await HoyoAccount.get_or_none(id=state.account_id)
        if data is None or account is None:
            return None
        await HoyoAccount.load_show_uid(account)

        view = cls(account, author=i.user, locale=await get_locale(i), sid=sid, state=state)
        view._collection = cls._parse_collection(data)
        if state.card_index is None:
            view.show_overview()
        else:
            view.show_card(state.card_index)
        return view

    @staticmethod
    def _parse_collection(data: Mapping[str, Any]) -> genshin.models.LunarArcanaCollection:
        return genshin.models.LunarArcanaCollection(**data)

    @property
    def collection(self) -> genshin.models.LunarArcanaCollection:
        if self._collection is None:
            msg = "Lunar arcana collection is not fetched yet"
            raise ValueError(msg)
        return self._collection

    def show_overview(self) -> None:
        self.state.card_index = None
        self.clear_items()
        self.add_item(
            ui.Container(
                ui.TextDisplay(f"-# {self.account.display}"),
                discord.ui.MediaGallery(discord.MediaGalleryItem(self.state.overview_url)),
                ui.ActionRow(BrowseCardsButton()),
            )
        )

    def show_card(self, index: int) -> None:
        card = self.collection.cards[index]
        if card.unlocked:
            status = LocaleStr(key="lunar_arcana_owned_count", count=card.unlock_count)
            image_url = card.icon
        else:
            status = LocaleStr(key="lunar_arcana_card_locked")
            image_url = LUNAR_ARCANA_LOCKED_CARD_URL

        self.state.card_index = index
        self.clear_items()
        self.add_item(
            ui.Container(
                ui.TextDisplay(f"-# {self.account.display}"),
                ui.TextDisplay(
                    LocaleStr(
                        custom_str="## {numeral} · {name}\n{status}",
                        numeral=_numeral(index),
                        name=card.name,
                        status=status,
                    )
                ),
                discord.ui.MediaGallery(discord.MediaGalleryItem(image_url)),
                ui.ActionRow(CardSelect(self.collection.cards, index)),
                ui.ActionRow(BackToOverviewButton()),
            )
        )

    def _remember_overview_url(self, message: discord.Message) -> None:
        """Use the uploaded image's CDN URL so later edits don't depend on attachment references."""
        for component in message.components:
            if not isinstance(component, discord.components.Container):
                continue
            for child in component.children:
                if isinstance(child, discord.components.MediaGalleryComponent) and child.items:
                    self.state.overview_url = child.items[0].media.url
                    return

    async def start(self, i: Interaction) -> None:
        client = self.account.client
        client.set_lang(self.locale)
        theater = await client.get_imaginarium_theater(self.account.uid, raw=True)
        # Raw key of ImgTheater.lunar_arcana_collection, the only part of the theater shown
        collection_data = theater.get("tarot_card_state")
        if not collection_data:
            raise FeatureNotImplementedError(platform=self.account.platform, game=Game.GENSHIN)

        await self.save_data(i, collection_data)
        self._collection = self._parse_collection(collection_data)
        overview = await draw_lunar_arcana_card(
            DrawInput(
                dark_mode=True,
                locale=draw_locale(self.locale, self.account),
                session=i.client.session,
                filename=OVERVIEW_FILENAME,
                executor=i.client.executor,
                loop=i.client.loop,
            ),
            self._collection,
        )

        self.show_overview()
        await self.save(i)
        self.message = await i.edit_original_response(view=self, attachments=[overview])
        self._remember_overview_url(self.message)
        await self.save(i)


class BrowseCardsButton(ui.Button[LunarArcanaView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="lunar_arcana_browse_button_label"),
            style=discord.ButtonStyle.blurple,
            custom_id="lunar_arcana_browse",
        )

    async def callback(self, i: Interaction) -> None:
        # clear_items() detaches this button from the view, so grab it first
        view = self.view
        view.show_card(0)
        await i.response.edit_message(view=view)


class BackToOverviewButton(ui.Button[LunarArcanaView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="lunar_arcana_back_button_label"),
            emoji=BACK,
            custom_id="lunar_arcana_back",
        )

    async def callback(self, i: Interaction) -> None:
        view = self.view
        view.show_overview()
        await i.response.edit_message(view=view)


class CardSelect(ui.Select[LunarArcanaView]):
    def __init__(self, cards: Sequence[genshin.models.LunarArcanaCard], current: int) -> None:
        options = [
            ui.SelectOption(
                label=f"{_numeral(index)} · {card.name}",
                value=str(index),
                description=LocaleStr(key="lunar_arcana_owned_count", count=card.unlock_count)
                if card.unlocked
                else LocaleStr(key="lunar_arcana_card_locked"),
                default=index == current,
            )
            for index, card in enumerate(cards)
        ]
        super().__init__(
            options=options,
            placeholder=LocaleStr(key="lunar_arcana_select_placeholder"),
            custom_id="lunar_arcana_card",
        )

    async def callback(self, i: Interaction) -> None:
        view = self.view
        view.show_card(int(self.values[0]))
        await i.response.edit_message(view=view)
