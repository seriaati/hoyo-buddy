from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pydantic
import yatta
from discord import ButtonStyle

from hoyo_buddy.db import get_locale
from hoyo_buddy.hoyo.clients.yatta import YattaAPIClient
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
    ToggleButton,
)
from hoyo_buddy.ui.paginator import StaticPaginatorView, paginate_content
from hoyo_buddy.utils import ephemeral

if TYPE_CHECKING:
    from discord import Member, User

    from hoyo_buddy.embeds import DefaultEmbed
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class CharacterState(SessionState):
    character_id: int
    selected_page: int = 0
    character_level: int = 80
    main_skill_index: int = 0
    main_skill_levels: dict[int, int] = pydantic.Field(default_factory=dict)
    """Levels entered by the user, by main skill index."""
    sub_skill_index: int = 0
    eidolon_index: int = 0
    enhanced: bool = True
    story_index: int = 0
    voice_index: int = 0


class CharacterUI(ClassicSessionView[CharacterState]):
    kind = "hsr_search_character"
    state_model = CharacterState

    def __init__(
        self,
        character_id: int,
        *,
        author: User | Member,
        locale: Locale,
        state: CharacterState | None = None,
        sid: str | None = None,
    ) -> None:
        state = state or CharacterState(author_id=author.id, character_id=character_id)
        super().__init__(state, sid=sid, author=author, locale=locale)

        self._main_skill_max_levels: list[int] = []

        self._main_skill_embeds: list[DefaultEmbed] = []
        self._sub_skill_embeds: list[DefaultEmbed] = []
        self._eidolon_embeds: list[DefaultEmbed] = []
        self._story_embeds: list[DefaultEmbed] = []
        self._story_texts: list[str] = []
        self._voice_embeds: list[DefaultEmbed] = []
        self._character_embed: DefaultEmbed | None = None

        self._character_detail: yatta.CharacterDetail | None = None
        self._manual_avatar: dict[str, Any] | None = None

        self._sub_skills: list[yatta.BaseSkill] = []
        self._eidolons: list[yatta.CharacterEidolon] = []

    @staticmethod
    def _convert_manual_avatar(manual_avatar: dict[str, dict[str, str]]) -> dict[str, str]:
        return {stat_id: stat["name"] for stat_id, stat in manual_avatar.items()}

    @classmethod
    async def restore(cls, sid: str, state: CharacterState, i: Interaction) -> CharacterUI:
        view = cls(
            state.character_id, author=i.user, locale=await get_locale(i), state=state, sid=sid
        )
        await view._load()
        view._setup_items()
        return view

    async def _load(self) -> None:
        async with YattaAPIClient(self.locale) as api:
            character_detail = await api.fetch_character_detail(self.state.character_id)
            manual_avatar = await api.fetch_manual_avatar()

            self._character_detail = character_detail
            self._manual_avatar = manual_avatar

            main_skills = [
                (sk, skill.max_level)
                for skill in character_detail.traces.main_skills
                for sk in skill.skill_list
            ]
            self._main_skill_max_levels = [sk.max_level for sk, _ in main_skills]

            self._character_embed = api.get_character_details_embed(
                character_detail, self.state.character_level, manual_avatar
            )
            self._main_skill_embeds = [
                api.get_character_main_skill_embed(
                    sk, self.state.main_skill_levels.get(index, max_level)
                )
                for index, (sk, max_level) in enumerate(main_skills)
            ]
            self._load_traces_and_eidolons(api, character_detail)
            self._story_embeds = [
                api.get_character_story_embed(story)[0] for story in character_detail.script.stories
            ]
            self._story_texts = [
                api.get_character_story_embed(story)[1] for story in character_detail.script.stories
            ]
            self._voice_embeds = [
                api.get_character_voice_embed(voice, self.state.character_id)
                for voice in character_detail.script.voices
            ]

    def _load_traces_and_eidolons(
        self, api: YattaAPIClient, character_detail: yatta.CharacterDetail
    ) -> None:
        traces = character_detail.traces
        eidolons = character_detail.eidolons
        if self.state.enhanced:
            traces = character_detail.enhanced_traces or traces
            eidolons = character_detail.enhanced_eidolons or eidolons

        self._sub_skills = traces.sub_skills
        self._eidolons = eidolons
        self._sub_skill_embeds = [
            api.get_character_sub_skill_embed(skill) for skill in self._sub_skills
        ]
        self._eidolon_embeds = [
            api.get_character_eidolon_embed(eidolon) for eidolon in self._eidolons
        ]

    async def start(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))
        await self._load()
        await self.save(i)
        await self.update(i)
        self.message = await i.original_response()

    def _build_yatta_ui_embed(self) -> DefaultEmbed | None:
        assert isinstance(self._character_detail, yatta.CharacterDetail)

        match self.state.selected_page:
            case 0:
                embed = self._character_embed
                self.add_item(EnterCharacterLevel(LocaleStr(key="change_character_level_label")))
            case 1:
                embed = self._main_skill_embeds[self.state.main_skill_index]
                self.add_item(
                    EnterSkilLevel(
                        label=LocaleStr(key="change_skill_level_label"),
                        skill_max_level=self._main_skill_max_levels[self.state.main_skill_index],
                    )
                )
                options: list[SelectOption] = []
                index = 0
                for skill in self._character_detail.traces.main_skills:
                    for sk in skill.skill_list:
                        options.append(
                            SelectOption(
                                label=f"{sk.type}: {sk.name}",
                                value=str(index),
                                default=index == self.state.main_skill_index,
                            )
                        )
                        index += 1
                self.add_item(ItemSelector(options, "main_skill_index"))
            case 2:
                embed = self._eidolon_embeds[self.state.eidolon_index]
                if self._character_detail.has_enhancement:
                    self.add_item(EnhancementToggle(current_toggle=self.state.enhanced))
                self.add_item(
                    ItemSelector(
                        [
                            SelectOption(
                                label=f"{index + 1}. {e.name}",
                                value=str(index),
                                default=index == self.state.eidolon_index,
                            )
                            for index, e in enumerate(self._eidolons)
                        ],
                        "eidolon_index",
                    )
                )
            case 3:
                embed = self._sub_skill_embeds[self.state.sub_skill_index]
                if self._character_detail.has_enhancement:
                    self.add_item(EnhancementToggle(current_toggle=self.state.enhanced))
                self.add_item(
                    ItemSelector(
                        [
                            SelectOption(
                                label=f"{s.name}",
                                value=str(index),
                                default=index == self.state.sub_skill_index,
                            )
                            for index, s in enumerate(self._sub_skills)
                            if s.point_type == "Special" and s.name is not None
                        ],
                        "sub_skill_index",
                    )
                )
            case 4:
                embed = self._story_embeds[self.state.story_index]
                self.add_item(ViewStoryContentButton(self._story_texts[self.state.story_index]))
                self.add_item(
                    ItemSelector(
                        [
                            SelectOption(
                                label=s.title,
                                value=str(index),
                                default=index == self.state.story_index,
                            )
                            for index, s in enumerate(self._character_detail.script.stories)
                        ],
                        "story_index",
                    )
                )
            case 5:
                embed = self._voice_embeds[self.state.voice_index]
                self.add_item(
                    VoiceSelector(
                        custom_id="hsr_character_voice",
                        options=[
                            SelectOption(
                                label=v.title,
                                value=str(index),
                                default=index == self.state.voice_index,
                            )
                            for index, v in enumerate(self._character_detail.script.voices)
                            if v.audio is not None
                        ],
                    )
                )
            case _:
                msg = "Invalid page index"
                raise ValueError(msg)

        return embed

    def _generate_options(self) -> list[SelectOption]:
        options: list[SelectOption] = []

        options.append(
            SelectOption(
                label=LocaleStr(key="yatta_character_detail_page_label"),
                value="0",
                default=self.state.selected_page == 0,
            )
        )
        if self._main_skill_embeds:
            options.append(
                SelectOption(
                    label=LocaleStr(key="search.agent_page.skills"),
                    value="1",
                    default=self.state.selected_page == 1,
                )
            )
        if self._eidolon_embeds:
            options.append(
                SelectOption(
                    label=LocaleStr(key="yatta_character_eidolon_page_label"),
                    value="2",
                    default=self.state.selected_page == 2,
                )
            )
        if self._sub_skill_embeds:
            options.append(
                SelectOption(
                    label=LocaleStr(key="yatta_character_trace_page_label"),
                    value="3",
                    default=self.state.selected_page == 3,
                )
            )
        if self._story_embeds and not any(
            embed.description is None for embed in self._story_embeds
        ):
            options.append(
                SelectOption(
                    label=LocaleStr(key="character_stories_page_label"),
                    value="4",
                    default=self.state.selected_page == 4,
                )
            )
        if self._voice_embeds and not any(embed.title is None for embed in self._voice_embeds):
            options.append(
                SelectOption(
                    label=LocaleStr(key="character_voices_page_label"),
                    value="5",
                    default=self.state.selected_page == 5,
                )
            )

        return options

    def _setup_items(self) -> DefaultEmbed | None:
        self.clear_items()
        options = self._generate_options()
        self.add_item(PageSelector(options))
        return self._build_yatta_ui_embed()

    async def update(self, i: Interaction) -> None:
        if self._character_detail is None:
            msg = "Character detail not fetched"
            raise RuntimeError(msg)

        embed = self._setup_items()
        if i.response.is_done():
            await i.edit_original_response(embed=embed, view=self)
        else:
            await i.response.edit_message(embed=embed, view=self)


class PageSelector(Select["CharacterUI"]):
    def __init__(self, options: list[SelectOption]) -> None:
        super().__init__(options=options, row=4, custom_id="hsr_character_page")

    async def callback(self, i: Interaction) -> Any:
        self.view.state.selected_page = int(self.values[0])
        await self.view.update(i)


class ItemSelector(Select["CharacterUI"]):
    def __init__(self, options: list[SelectOption], index_name: str) -> None:
        super().__init__(options=options, custom_id=f"hsr_character_{index_name}")
        self._index_name = index_name

    async def callback(self, i: Interaction) -> Any:
        setattr(self.view.state, self._index_name, int(self.values[0]))
        await self.view.update(i)


class EnhancementToggle(ToggleButton[CharacterUI]):
    def __init__(self, *, current_toggle: bool) -> None:
        super().__init__(
            current_toggle=current_toggle,
            toggle_label=LocaleStr(key="yatta_character_enhancement_toggle_label"),
            custom_id="hsr_character_enhancement",
            row=0,
        )

    async def callback(self, i: Interaction) -> None:
        await super().callback(i, edit=False)
        assert self.view._character_detail is not None

        self.view.state.enhanced = self.current_toggle
        async with YattaAPIClient(self.view.locale) as api:
            self.view._load_traces_and_eidolons(api, self.view._character_detail)
        await self.view.update(i)


class SkillLevelModal(Modal):
    level: Label[TextInput] = Label(
        text=LocaleStr(key="characters.sorter.level"),
        component=TextInput(is_digit=True, min_value=1),
    )

    def __init__(self, max_level: int) -> None:
        super().__init__(title=LocaleStr(key="skill_level.modal.title"))
        self.level.max_value = max_level


class EnterSkilLevel(Button[CharacterUI]):
    def __init__(self, label: LocaleStr, skill_max_level: int) -> None:
        super().__init__(
            label=label, style=ButtonStyle.blurple, custom_id="hsr_character_skill_level"
        )
        self._skill_max_level = skill_max_level

    async def callback(self, i: Interaction) -> Any:
        modal = SkillLevelModal(self._skill_max_level)
        modal.translate(self.view.locale)
        await i.response.send_modal(modal)
        timed_out = await modal.wait()
        if timed_out:
            return

        assert self.view._character_detail is not None

        level = self.view.state.main_skill_levels[self.view.state.main_skill_index] = int(
            modal.level.value
        )

        async with YattaAPIClient(self.view.locale) as api:
            skills = [
                sk
                for skill in self.view._character_detail.traces.main_skills
                for sk in skill.skill_list
            ]
            self.view._main_skill_embeds[self.view.state.main_skill_index] = (
                api.get_character_main_skill_embed(skills[self.view.state.main_skill_index], level)
            )

        await self.view.update(i)


class CharacterLevelModal(Modal):
    level: Label[TextInput] = Label(
        text=LocaleStr(key="characters.sorter.level"),
        component=TextInput(is_digit=True, min_value=1, max_value=80),
    )


class EnterCharacterLevel(Button[CharacterUI]):
    def __init__(self, label: LocaleStr) -> None:
        super().__init__(label=label, style=ButtonStyle.blurple, custom_id="hsr_character_level")

    async def callback(self, i: Interaction) -> Any:
        modal = CharacterLevelModal(title=LocaleStr(key="chara_level.modal.title"))
        modal.translate(self.view.locale)
        await i.response.send_modal(modal)
        timed_out = await modal.wait()
        if timed_out:
            return

        assert self.view._character_detail is not None
        assert self.view._manual_avatar is not None

        self.view.state.character_level = int(modal.level.value)

        async with YattaAPIClient(self.view.locale) as api:
            self.view._character_embed = api.get_character_details_embed(
                self.view._character_detail,
                self.view.state.character_level,
                self.view._manual_avatar,
            )
        await self.view.update(i)


class VoiceSelector(PaginatorSelect[CharacterUI]):
    async def callback(self, i: Interaction) -> Any:
        changed = self.update_page()
        if changed:
            return await i.response.edit_message(view=self.view)

        self.view.state.voice_index = int(self.values[0])
        await self.view.update(i)
        return None


class ViewStoryContentButton(Button[CharacterUI]):
    def __init__(self, content: str) -> None:
        super().__init__(
            label=LocaleStr(key="events_view_content_label"),
            style=ButtonStyle.blurple,
            custom_id="hsr_character_story_content",
        )
        self.content = content

    async def callback(self, i: Interaction) -> Any:
        pages = paginate_content(self.content)
        view = StaticPaginatorView(pages, author=i.user, locale=self.view.locale)
        await view.start(i, followup=True, ephemeral=True)
