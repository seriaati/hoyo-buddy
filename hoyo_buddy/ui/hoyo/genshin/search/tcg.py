from __future__ import annotations

from typing import TYPE_CHECKING

from discord import ButtonStyle

from hoyo_buddy.db import get_locale
from hoyo_buddy.hoyo.clients.ambr import AmbrAPIClient
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui import Button, ClassicSessionView, Select, SelectOption, SessionState
from hoyo_buddy.utils import ephemeral

if TYPE_CHECKING:
    from ambr.models import CardTalent, TCGCardDetail
    from discord import Member, User

    from hoyo_buddy.embeds import DefaultEmbed
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class TCGCardState(SessionState):
    card_id: int
    current_talent_id: str | None = None


class TCGCardUI(ClassicSessionView[TCGCardState]):
    kind = "gi_search_tcg"
    state_model = TCGCardState

    def __init__(
        self,
        card_id: int,
        *,
        author: User | Member,
        locale: Locale,
        state: TCGCardState | None = None,
        sid: str | None = None,
    ) -> None:
        state = state or TCGCardState(author_id=author.id, card_id=card_id)
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.card_embed: DefaultEmbed | None = None
        self.card: TCGCardDetail | None = None

        self.dictionary_embed: DefaultEmbed | None = None

        self.talent_embeds: dict[str, DefaultEmbed] = {}

    @classmethod
    async def restore(cls, sid: str, state: TCGCardState, i: Interaction) -> TCGCardUI:
        view = cls(state.card_id, author=i.user, locale=await get_locale(i), state=state, sid=sid)
        await view._load()
        view._setup_items()
        return view

    @property
    def current_talent_id(self) -> str | None:
        return self.state.current_talent_id

    @current_talent_id.setter
    def current_talent_id(self, value: str | None) -> None:
        self.state.current_talent_id = value

    def _setup_items(self) -> None:
        card = self.card
        if card is None:
            return

        self.clear_items()
        self.add_item(ViewCardButton())
        if card.dictionaries:
            self.add_item(ViewDictionaryButton())
        if card.talents:
            self.add_item(CardTalentSelector(card.talents, self.current_talent_id))

    async def _load(self) -> None:
        async with AmbrAPIClient(self.locale) as api:
            card = await api.fetch_tcg_card_detail(self.state.card_id)
            self.card = card
            if card.talents:
                for talent in card.talents:
                    self.talent_embeds[talent.id] = api.get_tcg_card_talent_embed(
                        talent, card.dictionaries
                    )
            if card.dictionaries:
                self.dictionary_embed = api.get_tcg_card_dictionaries_embed(card.dictionaries)
            self.card_embed = api.get_tcg_card_embed(card)

    async def start(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))
        await self._load()
        self._setup_items()
        await self.save(i)
        self.message = await i.edit_original_response(embed=self.card_embed, view=self)


class ViewCardButton(Button[TCGCardUI]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="view_card_button_label"),
            style=ButtonStyle.primary,
            custom_id="tcg_card",
        )

    async def callback(self, i: Interaction) -> None:
        view = self.view
        if view.card_embed is None:
            return

        view.current_talent_id = None
        view._setup_items()
        await i.response.edit_message(embed=view.card_embed, view=view)


class ViewDictionaryButton(Button[TCGCardUI]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="view_dictionary_button_label"),
            style=ButtonStyle.primary,
            custom_id="tcg_dictionary",
        )

    async def callback(self, i: Interaction) -> None:
        view = self.view
        if view.dictionary_embed is None:
            return

        view.current_talent_id = None
        view._setup_items()
        await i.response.edit_message(embed=view.dictionary_embed, view=view)


class CardTalentSelector(Select[TCGCardUI]):
    def __init__(self, talents: list[CardTalent], current_talent_id: str | None = None) -> None:
        super().__init__(
            placeholder="Select a talent to view",
            options=[
                SelectOption(label=t.name or "???", value=t.id, default=current_talent_id == t.id)
                for t in talents
            ],
            custom_id="tcg_talent",
        )
        self.talents = talents

    async def callback(self, i: Interaction) -> None:
        view = self.view
        talent_id = view.current_talent_id = self.values[0]
        talent_embed = view.talent_embeds.get(talent_id)
        if talent_embed is None:
            return

        view._setup_items()
        await i.response.edit_message(embed=talent_embed, view=view)
