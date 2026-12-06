from __future__ import annotations

from typing import TYPE_CHECKING, Any

from discord import ButtonStyle

from hoyo_buddy.db import get_locale
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.exceptions import InvalidQueryError
from hoyo_buddy.hoyo.clients.yatta import YattaAPIClient
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui import (
    Button,
    ClassicSessionView,
    Label,
    Modal,
    Select,
    SelectOption,
    SessionState,
    TextInput,
)
from hoyo_buddy.utils import ephemeral

if TYPE_CHECKING:
    from discord import Member, User

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class LightConeState(SessionState):
    light_cone_id: str
    light_cone_level: int = 80
    superimpose: int = 1


class LightConeUI(ClassicSessionView[LightConeState]):
    kind = "hsr_search_light_cone"
    state_model = LightConeState

    def __init__(
        self,
        light_cone_id: str,
        *,
        author: User | Member,
        locale: Locale,
        state: LightConeState | None = None,
        sid: str | None = None,
    ) -> None:
        state = state or LightConeState(author_id=author.id, light_cone_id=light_cone_id)
        super().__init__(state, sid=sid, author=author, locale=locale)

    @classmethod
    async def restore(cls, sid: str, state: LightConeState, i: Interaction) -> LightConeUI:
        view = cls(
            state.light_cone_id, author=i.user, locale=await get_locale(i), state=state, sid=sid
        )
        await view._fetch_embed()
        view._setup_items()
        return view

    @staticmethod
    def _convert_manual_avatar(manual_avatar: dict[str, dict[str, str]]) -> dict[str, str]:
        return {stat_id: stat["name"] for stat_id, stat in manual_avatar.items()}

    async def _fetch_embed(self) -> DefaultEmbed:
        async with YattaAPIClient(self.locale) as api:
            try:
                light_cone_id = int(self.state.light_cone_id)
            except ValueError:
                raise InvalidQueryError from None

            lc_detail = await api.fetch_light_cone_detail(light_cone_id)
            self._lc_detail = lc_detail
            manual_avatar = await api.fetch_manual_avatar()
            return api.get_light_cone_embed(
                lc_detail, self.state.light_cone_level, self.state.superimpose, manual_avatar
            )

    def _setup_items(self) -> None:
        self.clear_items()
        self.add_item(
            EnterLightConeLevel(label=LocaleStr(key="enter_light_cone_level.button.label"))
        )
        self.add_item(
            SuperimposeSelect(
                min_superimpose=1, max_superimpose=5, current_superimpose=self.state.superimpose
            )
        )
        self.add_item(ShowStoryButton())

    async def start(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))
        embed = await self._fetch_embed()
        self._setup_items()
        await self.save(i)
        await i.edit_original_response(embed=embed, view=self)
        self.message = await i.original_response()


class LightConeLevelModal(Modal):
    level: Label[TextInput] = Label(
        text=LocaleStr(key="characters.sorter.level"),
        component=TextInput(placeholder="80", is_digit=True, min_value=1, max_value=80),
    )


class EnterLightConeLevel(Button[LightConeUI]):
    def __init__(self, label: LocaleStr) -> None:
        super().__init__(label=label, style=ButtonStyle.blurple, custom_id="lc_level")

    async def callback(self, i: Interaction) -> Any:
        view = self.view
        modal = LightConeLevelModal(title=LocaleStr(key="weapon_level.modal.title"))
        modal.translate(view.locale)
        await i.response.send_modal(modal)
        timed_out = await modal.wait()
        if timed_out:
            return

        view.state.light_cone_level = int(modal.level.value)
        embed = await view._fetch_embed()
        view._setup_items()
        await i.edit_original_response(embed=embed, view=view)


class SuperimposeSelect(Select[LightConeUI]):
    def __init__(
        self, *, min_superimpose: int, max_superimpose: int, current_superimpose: int
    ) -> None:
        super().__init__(
            options=[
                SelectOption(
                    label=LocaleStr(s=i, key="superimpose_indicator"),
                    value=str(i),
                    default=current_superimpose == i,
                )
                for i in range(min_superimpose, max_superimpose + 1)
            ],
            custom_id="lc_superimpose",
        )

    async def callback(self, i: Interaction) -> Any:
        view = self.view
        view.state.superimpose = int(self.values[0])
        embed = await view._fetch_embed()
        view._setup_items()
        await i.response.edit_message(embed=embed, view=view)


class ShowStoryButton(Button[LightConeUI]):
    def __init__(self) -> None:
        super().__init__(label=LocaleStr(key="read_story.button.label"), custom_id="lc_story")

    async def callback(self, i: Interaction) -> Any:
        assert self.view._lc_detail is not None
        embed = DefaultEmbed(
            self.view.locale,
            title=self.view._lc_detail.name,
            description=self.view._lc_detail.description,
        )
        await i.response.send_message(embed=embed, ephemeral=True)
