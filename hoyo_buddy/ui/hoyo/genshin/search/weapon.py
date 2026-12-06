from __future__ import annotations

from typing import TYPE_CHECKING, Any

from discord import ButtonStyle

from hoyo_buddy.db import get_locale
from hoyo_buddy.exceptions import InvalidQueryError
from hoyo_buddy.hoyo.clients.ambr import AmbrAPIClient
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

    from hoyo_buddy.embeds import DefaultEmbed
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class WeaponState(SessionState):
    weapon_id: str
    weapon_level: int = 90
    refinement: int = 1


class WeaponUI(ClassicSessionView[WeaponState]):
    kind = "gi_search_weapon"
    state_model = WeaponState

    def __init__(
        self,
        weapon_id: str,
        *,
        author: User | Member,
        locale: Locale,
        state: WeaponState | None = None,
        sid: str | None = None,
    ) -> None:
        state = state or WeaponState(author_id=author.id, weapon_id=weapon_id)
        super().__init__(state, sid=sid, author=author, locale=locale)

        self.max_refinement = 1

    @classmethod
    async def restore(cls, sid: str, state: WeaponState, i: Interaction) -> WeaponUI:
        view = cls(state.weapon_id, author=i.user, locale=await get_locale(i), state=state, sid=sid)
        await view._get_embed()
        view._setup_items()
        return view

    @property
    def weapon_id(self) -> str:
        return self.state.weapon_id

    @property
    def weapon_level(self) -> int:
        return self.state.weapon_level

    @weapon_level.setter
    def weapon_level(self, value: int) -> None:
        self.state.weapon_level = value

    @property
    def refinement(self) -> int:
        return self.state.refinement

    @refinement.setter
    def refinement(self, value: int) -> None:
        self.state.refinement = value

    async def _fetch_weapon_embed(self) -> DefaultEmbed:
        async with AmbrAPIClient(self.locale) as api:
            try:
                weapon_id = int(self.weapon_id)
            except ValueError:
                raise InvalidQueryError from None

            weapon_detail = await api.fetch_weapon_detail(weapon_id)
            weapon_curve = await api.fetch_weapon_curve()
            manual_weapon = await api.fetch_manual_weapon()
            embed = api.get_weapon_embed(
                weapon_detail, self.weapon_level, self.refinement, weapon_curve, manual_weapon
            )
            self.max_refinement = len(weapon_detail.upgrade.awaken_cost) + 1

            return embed

    async def _get_embed(self) -> DefaultEmbed:
        return await self._fetch_weapon_embed()

    def _setup_items(self) -> None:
        self.clear_items()
        self.add_item(EnterWeaponLevel(label=LocaleStr(key="change_weapon_level_label")))
        self.add_item(
            RefinementSelector(
                min_refinement=1,
                max_refinement=self.max_refinement,
                current_refinement=self.refinement,
            )
        )

    async def start(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))
        embed = await self._get_embed()
        self._setup_items()
        await self.save(i)
        await i.edit_original_response(embed=embed, view=self)
        self.message = await i.original_response()


class WeaponLevelModal(Modal):
    level: Label[TextInput] = Label(
        text=LocaleStr(key="characters.sorter.level"),
        component=TextInput(placeholder="90", is_digit=True, min_value=1, max_value=90),
    )


class EnterWeaponLevel(Button[WeaponUI]):
    def __init__(self, label: LocaleStr) -> None:
        super().__init__(label=label, style=ButtonStyle.blurple, custom_id="weapon_level")

    async def callback(self, i: Interaction) -> Any:
        view = self.view
        modal = WeaponLevelModal(title=LocaleStr(key="weapon_level.modal.title"))
        modal.translate(view.locale)
        await i.response.send_modal(modal)
        timed_out = await modal.wait()
        if timed_out:
            return

        view.weapon_level = int(modal.level.value)
        embed = await view._get_embed()
        view._setup_items()
        await i.edit_original_response(embed=embed, view=view)


class RefinementSelector(Select["WeaponUI"]):
    def __init__(
        self, *, min_refinement: int, max_refinement: int, current_refinement: int
    ) -> None:
        super().__init__(
            options=[
                SelectOption(
                    label=LocaleStr(r=i, key="refinement_indicator"),
                    value=str(i),
                    default=current_refinement == i,
                )
                for i in range(min_refinement, max_refinement + 1)
            ],
            custom_id="weapon_refinement",
        )

    async def callback(self, i: Interaction) -> Any:
        view = self.view
        view.refinement = int(self.values[0])
        embed = await view._get_embed()
        view._setup_items()
        await i.response.edit_message(embed=embed, view=view)
