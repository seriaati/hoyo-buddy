from __future__ import annotations

from itertools import starmap
from typing import TYPE_CHECKING

from discord import ButtonStyle, app_commands

from hoyo_buddy import ui
from hoyo_buddy.db import get_locale
from hoyo_buddy.draw.main_funcs import draw_item_list_card
from hoyo_buddy.hoyo.clients.ambr import AmbrAPIClient
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.models import DrawInput
from hoyo_buddy.ui import Button, Select, SelectOption, SessionState
from hoyo_buddy.utils import ephemeral, get_now

if TYPE_CHECKING:
    import discord
    from ambr.models import Abyss, AbyssResponse
    from discord import Member, User

    from hoyo_buddy.embeds import DefaultEmbed
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.models import ItemWithDescription
    from hoyo_buddy.types import Interaction


class AbyssEnemyState(SessionState):
    dark_mode: bool
    season_index: int
    floor_index: int = 11
    chamber_index: int = 0
    wave_index: int = 0


class AbyssEnemyView(ui.SessionView[AbyssEnemyState]):
    kind = "abyss_enemy"
    state_model = AbyssEnemyState

    def __init__(
        self,
        index: int,
        *,
        dark_mode: bool,
        author: User | Member,
        locale: Locale,
        sid: str | None = None,
        state: AbyssEnemyState | None = None,
    ) -> None:
        if state is None:
            state = AbyssEnemyState(author_id=author.id, dark_mode=dark_mode, season_index=index)
        super().__init__(state, sid=sid, author=author, locale=locale)

        self._abyss_data: AbyssResponse | None = None
        self._monster_curve: dict[str, dict[str, dict[str, float]]] | None = None
        self._rows: list[list[Button[AbyssEnemyView] | Select[AbyssEnemyView]]] = []

    @staticmethod
    async def get_autocomplete_choices() -> list[app_commands.Choice[str]]:
        async with AmbrAPIClient() as client:
            abyss_data = await client.fetch_abyss_data()

        result: list[app_commands.Choice[str]] = []
        for index, item in enumerate(abyss_data.abyss_items):
            name = f"{item.open_time.strftime('%m/%d/%Y')} ~ {item.close_time.strftime('%m/%d/%Y')}"
            now = get_now().replace(tzinfo=None)
            if item.open_time <= now <= item.close_time:
                name += " (✦)"
            result.append(app_commands.Choice(name=name, value=str(index)))

        return result

    @classmethod
    async def restore(
        cls, sid: str, state: AbyssEnemyState, i: Interaction
    ) -> AbyssEnemyView | None:
        view = cls(
            state.season_index,
            dark_mode=state.dark_mode,
            author=i.user,
            locale=await get_locale(i),
            sid=sid,
            state=state,
        )
        await view._fetch_data()
        items = await view._render_ui()
        view._update_item_styles(len(items))
        return view

    def add_items(self) -> None:
        assert self._abyss_data is not None

        self._rows = [
            [AbyssSeasonSelector(self._abyss_data.abyss_items, self.state.season_index)],
            [FloorSelect(self.state.floor_index)],
            [ChamberButton(chamber_index) for chamber_index in range(3)],
            [WaveButton(wave_index) for wave_index in range(2)],
        ]

    def render(self, embed: discord.Embed) -> None:
        self.clear_items()
        self.add_item(ui.EmbedContainer(embed, *starmap(ui.ActionRow, self._rows)))

    def _update_item_styles(self, item_num: int) -> None:
        # Update chamber button color
        for index in range(3):
            chamber_btn: ChamberButton = self.get_item(f"chamber_{index}_btn")
            chamber_btn.style = (
                ButtonStyle.secondary if index != self.state.chamber_index else ButtonStyle.primary
            )

        # Disable wave buttons if there is only one wave
        if item_num == 1:
            # Reset wave index
            self.state.wave_index = 0
            for index in range(2):
                disabled_wave_btn: WaveButton = self.get_item(f"wave_{index}_btn")
                disabled_wave_btn.disabled = True

        # Update wave button color
        for index in range(2):
            wave_btn: WaveButton = self.get_item(f"wave_{index}_btn")
            wave_btn.style = (
                ButtonStyle.secondary if index != self.state.wave_index else ButtonStyle.primary
            )

    async def _get_embed_and_enemy_items(
        self,
    ) -> tuple[DefaultEmbed, tuple[list[ItemWithDescription], list[ItemWithDescription]]]:
        assert self._abyss_data is not None
        assert self._monster_curve is not None

        async with AmbrAPIClient(self.locale) as client:
            abyss = self._abyss_data.abyss_items[self.state.season_index]

            floor = (
                abyss.abyssal_moon_spire.floors[self.state.floor_index - 8]
                if self.state.floor_index > 7
                else abyss.abyss_corridor.floors[self.state.floor_index]
            )
            chamber = floor.chambers[self.state.chamber_index]

            embed = client.get_abyss_chamber_embed_with_floor_info(
                floor, self.state.floor_index, chamber, self.state.chamber_index, abyss.blessing
            )
            embed.set_image(url="attachment://enemies.webp")

            items = client.get_abyss_chamber_enemy_items(
                chamber,
                enemies=self._abyss_data.enemies,
                floor=self.state.floor_index + 1,
                floor_enemy_level=floor.override_enemy_level,
                monster_curve=self._monster_curve,
            )

        return embed, items

    async def _render_ui(self) -> tuple[list[ItemWithDescription], list[ItemWithDescription]]:
        embed, items = await self._get_embed_and_enemy_items()
        self.add_items()
        self.render(embed)
        return items

    async def _draw_and_render(self, i: Interaction) -> discord.File:
        items = await self._render_ui()

        # Draw card
        file_ = await draw_item_list_card(
            DrawInput(
                dark_mode=self.state.dark_mode,
                locale=self.locale,
                session=i.client.session,
                filename="enemies.webp",
                executor=i.client.executor,
                loop=i.client.loop,
            ),
            items[self.state.wave_index],
        )

        # Update item styles
        self._update_item_styles(len(items))
        return file_

    async def _update(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))
        file_ = await self._draw_and_render(i)
        await i.edit_original_response(attachments=[file_], view=self)

    async def _fetch_data(self) -> None:
        async with AmbrAPIClient(self.locale) as client:
            self._abyss_data = await client.fetch_abyss_data()
            self._monster_curve = await client.fetch_monster_curve()

    async def start(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))
        await self._fetch_data()
        file_ = await self._draw_and_render(i)
        await self.save(i)
        await i.edit_original_response(attachments=[file_], view=self)
        self.message = await i.original_response()


class FloorSelect(Select[AbyssEnemyView]):
    def __init__(self, floor_index: int) -> None:
        super().__init__(
            options=[
                SelectOption(
                    label=LocaleStr(key="floor_select_label", value=str(index + 1)),
                    value=str(index),
                    default=index == floor_index,
                )
                for index in reversed(range(12))
            ],
            row=1,
            custom_id="abyss_enemy.floor_select",
        )

    async def callback(self, i: Interaction) -> None:
        self.view.state.floor_index = int(self.values[0])
        self.view.state.chamber_index = 0
        self.view.state.wave_index = 0
        self.update_options_defaults()
        await self.view._update(i)


class ChamberButton(Button[AbyssEnemyView]):
    def __init__(self, chamber_index: int) -> None:
        super().__init__(
            label=LocaleStr(key="chamber_button_label", value=str(chamber_index + 1)),
            custom_id=f"chamber_{chamber_index}_btn",
            row=2,
        )

        self._chamber_index = chamber_index

    async def callback(self, i: Interaction) -> None:
        self.view.state.chamber_index = self._chamber_index
        self.view.state.wave_index = 0
        await self.view._update(i)


class WaveButton(Button[AbyssEnemyView]):
    def __init__(self, wave_index: int) -> None:
        super().__init__(
            label=LocaleStr(key="wave_button_label", value=str(wave_index + 1)),
            custom_id=f"wave_{wave_index}_btn",
            row=3,
        )

        self._wave_index = wave_index

    async def callback(self, i: Interaction) -> None:
        self.view.state.wave_index = self._wave_index
        await self.view._update(i)


class AbyssSeasonSelector(Select[AbyssEnemyView]):
    def __init__(self, abyss_items: list[Abyss], current: int) -> None:
        super().__init__(
            options=[
                SelectOption(
                    label=f"{item.open_time.strftime('%m/%d/%Y')} ~ {item.close_time.strftime('%m/%d/%Y')}",
                    value=str(index),
                    default=index == current,
                )
                for index, item in enumerate(abyss_items)
            ],
            row=0,
            custom_id="abyss_enemy.season_select",
        )

    async def callback(self, i: Interaction) -> None:
        self.view.state.season_index = int(self.values[0])
        self.view.state.floor_index = 11
        self.view.state.chamber_index = 0
        self.view.state.wave_index = 0
        await self.view._update(i)
