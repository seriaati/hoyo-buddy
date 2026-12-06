from __future__ import annotations

from typing import TYPE_CHECKING, Any

from discord import ButtonStyle

from hoyo_buddy.constants import GI_SKILL_TYPE_KEYS
from hoyo_buddy.db import get_locale
from hoyo_buddy.hoyo.clients.ambr import AmbrAPIClient
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui import (
    Button,
    ClassicSessionView,
    Label,
    Modal,
    PaginatorSelect,
    Select,
    SelectOption,
    SessionState,
    TextInput,
)
from hoyo_buddy.utils import ephemeral

if TYPE_CHECKING:
    import ambr
    from discord import Member, User

    from hoyo_buddy.embeds import DefaultEmbed
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class CharacterState(SessionState):
    character_id: str
    character_level: int = 90
    talent_index: int = 0
    talent_level: int = 10
    const_index: int = 0
    story_index: int = 0
    quote_index: int = 0
    selected_page: int = 0


class CharacterUI(ClassicSessionView[CharacterState]):
    kind = "gi_search_character"
    state_model = CharacterState

    def __init__(
        self,
        character_id: str,
        *,
        author: User | Member,
        locale: Locale,
        state: CharacterState | None = None,
        sid: str | None = None,
    ) -> None:
        state = state or CharacterState(author_id=author.id, character_id=character_id)
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.character_id = state.character_id
        self._available_pages: list[int] | None = None

    @classmethod
    async def restore(cls, sid: str, state: CharacterState, i: Interaction) -> CharacterUI:
        view = cls(
            state.character_id, author=i.user, locale=await get_locale(i), state=state, sid=sid
        )
        await view._setup_items()
        return view

    async def _get_available_pages(self) -> list[int]:
        if self._available_pages is not None:
            return self._available_pages

        async with AmbrAPIClient(self.locale) as api:
            character_fetter = await api.fetch_character_fetter(self.character_id)

        pages = [0, 1, 2]
        if character_fetter.stories:
            pages.append(3)
        if character_fetter.quotes:
            pages.append(4)
        self._available_pages = pages
        return pages

    async def fetch_character_embed(self) -> DefaultEmbed:
        async with AmbrAPIClient(self.locale) as api:
            character_detail = await api.fetch_character_detail(self.character_id)
            avatar_curve = await api.fetch_avatar_curve()
            manual_weapon = await api.fetch_manual_weapon()
            return api.get_character_embed(
                character_detail, self.state.character_level, avatar_curve, manual_weapon
            )

    async def fetch_talent_embed(self) -> tuple[DefaultEmbed, bool, list[ambr.Talent]]:
        async with AmbrAPIClient(self.locale) as api:
            character_detail = await api.fetch_character_detail(self.character_id)
            talent = character_detail.talents[self.state.talent_index]
            talent_max_level = self.state.talent_level if talent.upgrades else 0
            return (
                api.get_character_talent_embed(talent, talent_max_level),
                bool(talent.upgrades),
                character_detail.talents,
            )

    async def fetch_const_embed(self) -> tuple[DefaultEmbed, list[ambr.Constellation]]:
        async with AmbrAPIClient(self.locale) as api:
            character_detail = await api.fetch_character_detail(self.character_id)
            const = character_detail.constellations[self.state.const_index]
            return (api.get_character_constellation_embed(const), character_detail.constellations)

    async def fetch_story_embed(self) -> tuple[DefaultEmbed, list[ambr.Story]]:
        async with AmbrAPIClient(self.locale) as api:
            character_fetter = await api.fetch_character_fetter(self.character_id)
            story = character_fetter.stories[self.state.story_index]
            return (api.get_character_story_embed(story), character_fetter.stories)

    async def fetch_quote_embed(self) -> tuple[DefaultEmbed, list[ambr.Quote]]:
        async with AmbrAPIClient(self.locale) as api:
            character_fetter = await api.fetch_character_fetter(self.character_id)
            quote = character_fetter.quotes[self.state.quote_index]
            return (
                api.get_character_quote_embed(quote, self.character_id),
                character_fetter.quotes,
            )

    async def _setup_items(self) -> DefaultEmbed:
        self.clear_items()
        self.add_item(PageSelector(self.state.selected_page, await self._get_available_pages()))

        match self.state.selected_page:
            case 0:
                embed = await self.fetch_character_embed()
                self.add_item(
                    EnterCharacterLevel(label=LocaleStr(key="change_character_level_label"))
                )
            case 1:
                embed, upgradeable, talents = await self.fetch_talent_embed()
                if upgradeable:
                    self.add_item(
                        EnterTalentLevel(label=LocaleStr(key="change_talent_level_label"))
                    )

                talent_options: list[SelectOption] = []
                for index, talent in enumerate(talents):
                    skill_type_key = GI_SKILL_TYPE_KEYS.get(index)
                    label_prefix = (
                        LocaleStr(key=skill_type_key) if skill_type_key is not None else None
                    )
                    label = (
                        f"{label_prefix.translate(self.locale)}: {talent.name}"
                        if label_prefix is not None
                        else talent.name
                    )
                    talent_options.append(
                        SelectOption(
                            label=label, value=str(index), default=index == self.state.talent_index
                        )
                    )
                self.add_item(ItemSelector(talent_options, "talent_index"))
            case 2:
                embed, consts = await self.fetch_const_embed()
                self.add_item(
                    ItemSelector(
                        [
                            SelectOption(
                                label=f"{i + 1}. {c.name}",
                                value=str(i),
                                default=i == self.state.const_index,
                            )
                            for i, c in enumerate(consts)
                        ],
                        "const_index",
                    )
                )
            case 3:
                embed, stories = await self.fetch_story_embed()
                self.add_item(
                    ItemSelector(
                        [
                            SelectOption(
                                label=s.title, value=str(i), default=i == self.state.story_index
                            )
                            for i, s in enumerate(stories)
                        ],
                        "story_index",
                    )
                )
            case 4:
                embed, quotes = await self.fetch_quote_embed()
                self.add_item(
                    QuoteSelector(
                        [
                            SelectOption(
                                label=q.title, value=str(i), default=i == self.state.quote_index
                            )
                            for i, q in enumerate(quotes)
                        ],
                        custom_id="gi_character_quote",
                    )
                )
            case _:
                msg = f"Invalid page index: {self.state.selected_page}"
                raise ValueError(msg)

        return embed

    async def update(self, i: Interaction) -> None:
        if not i.response.is_done():
            await i.response.defer(ephemeral=ephemeral(i))

        embed = await self._setup_items()
        await i.edit_original_response(embed=embed, view=self)
        self.message = await i.original_response()

    async def start(self, i: Interaction) -> None:
        await self.save(i)
        await self.update(i)


class TalentLevelModal(Modal):
    level: Label[TextInput] = Label(
        text=LocaleStr(key="characters.sorter.level"),
        component=TextInput(placeholder="10", is_digit=True, min_value=1, max_value=10),
    )


class EnterTalentLevel(Button[CharacterUI]):
    def __init__(self, label: LocaleStr) -> None:
        super().__init__(
            label=label, style=ButtonStyle.blurple, custom_id="gi_character_talent_level"
        )

    async def callback(self, i: Interaction) -> Any:
        modal = TalentLevelModal(title=LocaleStr(key="talent_level.modal.title"))
        modal.translate(self.view.locale)
        await i.response.send_modal(modal)
        timed_out = await modal.wait()
        if timed_out:
            return

        self.view.state.talent_level = int(modal.level.value)
        await self.view.update(i)


class CharacterLevelModal(Modal):
    level: Label[TextInput] = Label(
        text=LocaleStr(key="characters.sorter.level"),
        component=TextInput(placeholder="90", is_digit=True, min_value=1, max_value=90),
    )


class EnterCharacterLevel(Button[CharacterUI]):
    def __init__(self, label: LocaleStr) -> None:
        super().__init__(label=label, style=ButtonStyle.blurple, custom_id="gi_character_level")

    async def callback(self, i: Interaction) -> Any:
        modal = CharacterLevelModal(title=LocaleStr(key="chara_level.modal.title"))
        modal.translate(self.view.locale)
        await i.response.send_modal(modal)
        timed_out = await modal.wait()
        if timed_out:
            return

        self.view.state.character_level = int(modal.level.value)
        await self.view.update(i)


class PageSelector(Select[CharacterUI]):
    def __init__(self, current: int, available_pages: list[int]) -> None:
        page_labels = {
            0: "character_profile_page_label",
            1: "character_talents_page_label",
            2: "character_const_page_label",
            3: "character_stories_page_label",
            4: "character_quotes_page_label",
        }
        options = [
            SelectOption(
                label=LocaleStr(key=page_labels[page]), value=str(page), default=current == page
            )
            for page in available_pages
        ]
        super().__init__(options=options, row=4, custom_id="gi_character_page")

    async def callback(self, i: Interaction) -> Any:
        self.view.state.selected_page = int(self.values[0])
        await self.view.update(i)


class ItemSelector(Select[CharacterUI]):
    def __init__(self, options: list[SelectOption], index_name: str) -> None:
        super().__init__(options=options, custom_id=f"gi_character_{index_name}")
        self.index_name = index_name

    async def callback(self, i: Interaction) -> Any:
        setattr(self.view.state, self.index_name, int(self.values[0]))
        await self.view.update(i)


class QuoteSelector(PaginatorSelect[CharacterUI]):
    async def callback(self, i: Interaction) -> Any:
        changed = self.update_page()
        if changed:
            return await i.response.edit_message(view=self.view)

        self.view.state.quote_index = int(self.values[0])
        await self.view.update(i)
        return None
