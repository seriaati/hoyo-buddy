from __future__ import annotations

import contextlib
import itertools
from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal, TypeAlias, cast

import ambr
import discord
from seria.utils import create_bullet_list

from hoyo_buddy import ui
from hoyo_buddy.constants import BLOCK_COLORS
from hoyo_buddy.db import get_locale
from hoyo_buddy.draw.main_funcs import draw_block_list_card
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.emojis import ARTIFACT_POS_EMOJIS
from hoyo_buddy.hoyo.clients.ambr import AmbrAPIClient
from hoyo_buddy.icons import get_element_icon
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.models import DoubleBlock, DrawInput, SingleBlock

if TYPE_CHECKING:
    from hoyo_buddy.bot import HoyoBuddy
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction, User

SynergyTeam: TypeAlias = Sequence[
    ambr.GWSynergyNormalCharacter | ambr.GWSynergyElementCharacter | ambr.GWSynergyFlexibleCharacter
]


class GIBuildState(ui.SessionState):
    character_id: str
    dark_mode: bool
    shown: Literal["start", "page", "build", "playstyle", "synergy"] = "start"
    page: str | None = None
    """Page selected in the page selector."""
    build: int | None = None
    """Index of the build selected in the build selector."""
    has_image: bool = False
    """Whether the shown page or synergy embed has its image, which isn't drawn without data."""


class GIBuildView(ui.SessionView[GIBuildState]):
    kind = "gi_build"
    state_model = GIBuildState

    def __init__(
        self,
        guide: ambr.CharacterGuide,
        characters: Sequence[ambr.Character],
        weapons: Sequence[ambr.Weapon],
        artifact_sets: Sequence[ambr.ArtifactSet],
        state: GIBuildState,
        *,
        author: User,
        locale: Locale,
        sid: str | None = None,
    ) -> None:
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.character_id = state.character_id
        self.guide = guide
        self.characters = characters
        self.weapons = weapons
        self.artifact_sets = artifact_sets
        self._rows: list[list[ui.Button[GIBuildView] | ui.Select[GIBuildView]]] = []

        if guide.aza_data is not None:
            self._rows.append([PageSelector(state.page)])

        if guide.gw_data is not None:
            if guide.gw_data.builds:
                self._rows.append([BuildSelector(guide.gw_data, state.build)])

            buttons: list[ui.Button[GIBuildView] | ui.Select[GIBuildView]] = []
            if guide.gw_data.synergies.teams:
                buttons.append(ShowSynergyButton(guide.gw_data.synergies.teams))
            if guide.gw_data.playstyle is not None:
                buttons.append(ShowPlaystyleButton())
            if buttons:
                self._rows.append(buttons)

    @classmethod
    async def create(
        cls, state: GIBuildState, *, author: User, locale: Locale, sid: str | None = None
    ) -> GIBuildView:
        async with AmbrAPIClient(locale) as client:
            guide = await client.fetch_character_guide(state.character_id)
            characters = await client.fetch_characters()
            weapons = await client.fetch_weapons()
            artifact_sets = await client.fetch_artifact_sets()

        return cls(
            guide, characters, weapons, artifact_sets, state, author=author, locale=locale, sid=sid
        )

    @classmethod
    async def restore(cls, sid: str, state: GIBuildState, i: Interaction) -> GIBuildView:
        view = await cls.create(state, author=i.user, locale=await get_locale(i), sid=sid)
        view.render(view.get_shown_embed())
        return view

    @property
    def character(self) -> ambr.Character:
        character = next((c for c in self.characters if c.id == self.character_id), None)
        if character is None:
            msg = f"No character found with id {self.character_id}"
            raise ValueError(msg)
        return character

    @property
    def start_embed(self) -> DefaultEmbed:
        character = self.character
        return DefaultEmbed(
            self.locale,
            title=LocaleStr(key="guide_title", name=character.name),
            description=LocaleStr(key="no_guide_available")
            if self.guide.aza_data is None and self.guide.gw_data is None
            else None,
        ).set_thumbnail(url=character.icon)

    def _get_use_rate_embed(self, key: str) -> DefaultEmbed:
        return (
            DefaultEmbed(self.locale, title=LocaleStr(key=key))
            .set_image(url="attachment://use_rate.webp")
            .set_author(name=self.character.name, icon_url=self.character.icon)
            .set_footer(text="genshin.aza.gg")
        )

    def get_const_use_rate_embed(self) -> DefaultEmbed:
        aza_data = self.guide.aza_data
        if aza_data is None:
            msg = "No aza data"
            raise ValueError(msg)

        consts = [
            f"C{const}: {rate * 100:.2f}%" for const, rate in aza_data.constellation_usage.items()
        ]
        return (
            DefaultEmbed(
                self.locale,
                title=LocaleStr(key="abyss_stats_const_use_rate"),
                description=create_bullet_list(consts),
            )
            .set_author(name=self.character.name, icon_url=self.character.icon)
            .set_footer(text="genshin.aza.gg")
        )

    def get_teammate_use_rate_embed(self) -> DefaultEmbed:
        return self._get_use_rate_embed("abyss_stats_teammate_use_rate")

    def get_weapon_use_rate_embed(self) -> DefaultEmbed:
        return self._get_use_rate_embed("abyss_stats_weapon_use_rate")

    def get_artifact_use_rate_embed(self) -> DefaultEmbed:
        return self._get_use_rate_embed("abyss_stats_artifact_use_rate")

    def get_page_embed(self, page: str) -> DefaultEmbed:
        getters = {
            "abyss_stats_const_use_rate": self.get_const_use_rate_embed,
            "abyss_stats_teammate_use_rate": self.get_teammate_use_rate_embed,
            "abyss_stats_weapon_use_rate": self.get_weapon_use_rate_embed,
            "abyss_stats_artifact_use_rate": self.get_artifact_use_rate_embed,
        }
        return getters[page]()

    def get_shown_embed(self) -> DefaultEmbed:
        state = self.state
        if state.shown == "page":
            embed = self.get_page_embed(cast("str", state.page))
        elif state.shown == "build":
            gw_data = cast("ambr.GWData", self.guide.gw_data)
            embed = self.get_gw_build_embed(gw_data.builds[cast("int", state.build)])
        elif state.shown == "playstyle":
            embed = self.get_playstyle_embed(self.guide)
        elif state.shown == "synergy":
            embed = self.get_synergy_embed()
        else:
            return self.start_embed

        if not state.has_image:
            embed.set_image(url=None)
        return embed

    async def draw_use_rate_image(
        self,
        items: Sequence[ambr.AzaBestItem],
        bot: HoyoBuddy,
        *,
        type_: Literal["character", "weapon"],
    ) -> discord.File | None:
        blocks: list[SingleBlock] = []

        for item in items:
            if type_ == "character":
                ambr_item = next((c for c in self.characters if c.id == str(item.id)), None)
            else:
                ambr_item = next((w for w in self.weapons if w.id == item.id), None)

            if ambr_item is None:
                continue

            blocks.append(
                SingleBlock(
                    icon=ambr_item.icon,
                    bg_color=BLOCK_COLORS[self.state.dark_mode][ambr_item.rarity],
                    bottom_text=f"{item.value * 100:.2f}%",
                )
            )

        if not blocks:
            return None

        chunked_blocks = itertools.batched(blocks, 4)
        return await draw_block_list_card(
            DrawInput(
                dark_mode=self.state.dark_mode,
                locale=self.locale,
                session=bot.session,
                executor=bot.executor,
                loop=bot.loop,
                filename="use_rate.webp",
            ),
            [list(chunk) for chunk in chunked_blocks],
        )

    async def draw_artifact_set_use_rate_image(
        self, best_sets: Sequence[ambr.AzaBestArtifactSets], bot: HoyoBuddy
    ) -> discord.File | None:
        blocks: list[SingleBlock | DoubleBlock] = []

        for sets in best_sets:
            is_double = len(sets.sets) == 2
            if is_double:
                set1 = sets.sets[0]
                ambr_set1 = next((s for s in self.artifact_sets if s.id == set1.id), None)
                if ambr_set1 is None:
                    continue

                set2 = sets.sets[1]
                ambr_set2 = next((s for s in self.artifact_sets if s.id == set2.id), None)
                if ambr_set2 is None:
                    continue

                block = DoubleBlock(
                    icon1=ambr_set1.icon,
                    icon2=ambr_set2.icon,
                    bg_color=BLOCK_COLORS[self.state.dark_mode][1],
                    flair_text1=str(set1.num),
                    flair_text2=str(set2.num),
                    bottom_text=f"{sets.value * 100:.1f}%",
                )
            else:
                set_ = sets.sets[0]
                ambr_set = next((s for s in self.artifact_sets if s.id == set_.id), None)
                if ambr_set is None:
                    continue

                block = SingleBlock(
                    icon=ambr_set.icon,
                    bg_color=BLOCK_COLORS[self.state.dark_mode][1],
                    flair_text=str(set_.num),
                    bottom_text=f"{sets.value * 100:.1f}%",
                )

            blocks.append(block)

        if not blocks:
            return None

        chunked_blocks = itertools.batched(blocks, 4)
        return await draw_block_list_card(
            DrawInput(
                dark_mode=self.state.dark_mode,
                locale=self.locale,
                session=bot.session,
                executor=bot.executor,
                loop=bot.loop,
                filename="use_rate.webp",
            ),
            [list(chunk) for chunk in chunked_blocks],
        )

    async def draw_synergy_teams_image(
        self, teams: Sequence[SynergyTeam], bot: HoyoBuddy
    ) -> discord.File | None:
        block_lists: list[list[SingleBlock]] = []

        for team in teams:
            blocks: list[SingleBlock] = []
            for char in team:
                if isinstance(char, ambr.GWSynergyNormalCharacter):
                    ambr_char = next((c for c in self.characters if c.id == str(char.id)), None)
                    if ambr_char is None:
                        continue
                    blocks.append(
                        SingleBlock(
                            icon=ambr_char.icon,
                            bg_color=BLOCK_COLORS[self.state.dark_mode][ambr_char.rarity],
                        )
                    )
                elif isinstance(char, ambr.GWSynergyElementCharacter):
                    icon = get_element_icon(char.element)
                    blocks.append(
                        SingleBlock(
                            icon=icon, bg_color=BLOCK_COLORS[self.state.dark_mode][1], icon_size=102
                        )
                    )
                else:
                    blocks.append(
                        SingleBlock(
                            icon="https://img.seria.moe/atJGEHUTsBlxYDBR.png",
                            bg_color=BLOCK_COLORS[self.state.dark_mode][1],
                        )
                    )

            block_lists.append(blocks)

        if not block_lists:
            return None

        return await draw_block_list_card(
            DrawInput(
                dark_mode=self.state.dark_mode,
                locale=self.locale,
                session=bot.session,
                executor=bot.executor,
                loop=bot.loop,
                filename="synergy_team.webp",
            ),
            block_lists,
        )

    def get_gw_build_embed(self, build: ambr.GWBuild) -> DefaultEmbed:
        embed = DefaultEmbed(self.locale, title=build.title)
        embed.set_footer(text=f"{build.credits}\nGenshin Wizard")

        for info in build.info:
            if info.value is None:
                continue

            value = info.value.replace("|", "\n")
            for pos, emoji in ARTIFACT_POS_EMOJIS.items():
                value = value.replace(f"<{pos}>", emoji)
            embed.add_field(name=info.name, value=value, inline=False)

        embed.set_author(name=self.character.name, icon_url=self.character.icon)
        return embed

    def get_playstyle_embed(self, guide: ambr.CharacterGuide) -> DefaultEmbed:
        assert guide.gw_data is not None
        assert guide.gw_data.playstyle is not None

        playstyle = guide.gw_data.playstyle
        embed = DefaultEmbed(self.locale, title=playstyle.title, description=playstyle.description)
        embed.set_footer(text=f"{playstyle.credits}\nGenshin Wizard")
        embed.set_author(name=self.character.name, icon_url=self.character.icon)
        return embed

    def get_synergy_embed(self) -> DefaultEmbed:
        assert self.guide.gw_data is not None
        synergy = self.guide.gw_data.synergies
        embed = DefaultEmbed(self.locale, title=synergy.title)
        embed.set_footer(text=f"{synergy.credits}\nGenshin Wizard")
        embed.set_image(url="attachment://synergy_team.webp")
        embed.set_author(name=self.character.name, icon_url=self.character.icon)

        if synergy.info:
            embed.description = synergy.info[0].value
        return embed

    def render(self, embed: discord.Embed) -> None:
        self.clear_items()
        self.add_item(ui.EmbedContainer(embed, *itertools.starmap(ui.ActionRow, self._rows)))

    async def start(self, i: Interaction) -> None:
        self.render(self.start_embed)
        await self.save(i)
        await i.followup.send(view=self)
        self.message = await i.original_response()


class PageSelector(ui.Select[GIBuildView]):
    def __init__(self, selected: str | None) -> None:
        self.pages = (
            "abyss_stats_const_use_rate",
            "abyss_stats_teammate_use_rate",
            "abyss_stats_weapon_use_rate",
            "abyss_stats_artifact_use_rate",
        )
        super().__init__(
            options=[
                ui.SelectOption(label=LocaleStr(key=key), value=key, default=key == selected)
                for key in self.pages
            ],
            placeholder=LocaleStr(key="search.agent_page.placeholder"),
            custom_id="page_selector",
        )

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)

        file_ = None
        page = self.values[0]
        aza_data = self.view.guide.aza_data
        assert aza_data is not None
        embed = self.view.get_page_embed(page)

        if page == "abyss_stats_teammate_use_rate":
            characters = list(aza_data.best_characters.values())
            characters.sort(key=lambda x: x.value, reverse=True)
            file_ = await self.view.draw_use_rate_image(
                characters[:16], i.client, type_="character"
            )

        elif page == "abyss_stats_weapon_use_rate":
            weapons = list(aza_data.best_weapons.values())
            weapons.sort(key=lambda x: x.value, reverse=True)
            file_ = await self.view.draw_use_rate_image(weapons[:16], i.client, type_="weapon")

        else:
            artifact_sets = aza_data.best_artifact_sets
            artifact_sets.sort(key=lambda x: x.value, reverse=True)
            file_ = await self.view.draw_artifact_set_use_rate_image(artifact_sets[:16], i.client)

        self.update_options_defaults()
        with contextlib.suppress(ValueError):
            build_selector: BuildSelector = self.view.get_item("build_selector")
            build_selector.reset_options_defaults()

        state = self.view.state
        state.shown = "page"
        state.page = page
        state.build = None
        state.has_image = file_ is not None
        if file_ is None:
            embed.set_image(url=None)
        self.view.render(embed)
        await self.unset_loading_state(i, attachments=[file_] if file_ is not None else [])


class BuildSelector(ui.Select[GIBuildView]):
    def __init__(self, gw_data: ambr.GWData, selected: int | None) -> None:
        options = [
            ui.SelectOption(label=build.title, value=str(index), default=index == selected)
            for index, build in enumerate(gw_data.builds)
        ]
        super().__init__(
            options=options,
            placeholder=LocaleStr(key="profile.build.select.placeholder"),
            custom_id="build_selector",
        )
        self.builds = gw_data.builds

    async def callback(self, i: Interaction) -> None:
        build = self.builds[int(self.values[0])]

        self.update_options_defaults()
        with contextlib.suppress(ValueError):
            page_selector: PageSelector = self.view.get_item("page_selector")
            page_selector.reset_options_defaults()

        state = self.view.state
        state.shown = "build"
        state.page = None
        state.build = int(self.values[0])
        self.view.render(self.view.get_gw_build_embed(build))
        await i.response.edit_message(attachments=[], view=self.view)


class ShowPlaystyleButton(ui.Button[GIBuildView]):
    def __init__(self) -> None:
        super().__init__(
            style=discord.ButtonStyle.blurple,
            label=LocaleStr(key="show_playstyle_button_label"),
            custom_id="gi_build_playstyle",
        )

    async def callback(self, i: Interaction) -> None:
        state = self.view.state
        with contextlib.suppress(ValueError):
            page_selector: PageSelector = self.view.get_item("page_selector")
            page_selector.reset_options_defaults()
            state.page = None
            build_selector: BuildSelector = self.view.get_item("build_selector")
            build_selector.reset_options_defaults()
            state.build = None

        state.shown = "playstyle"
        self.view.render(self.view.get_playstyle_embed(self.view.guide))
        await i.response.edit_message(attachments=[], view=self.view)


class ShowSynergyButton(ui.Button[GIBuildView]):
    def __init__(self, teams: Sequence[SynergyTeam]) -> None:
        super().__init__(
            style=discord.ButtonStyle.blurple,
            label=LocaleStr(key="show_synergy_button_label"),
            custom_id="gi_build_synergy",
        )
        self.teams = teams

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        embed = self.view.get_synergy_embed()
        file_ = await self.view.draw_synergy_teams_image(self.teams, i.client)
        self.view.state.shown = "synergy"
        self.view.state.has_image = file_ is not None
        if file_ is None:
            embed.set_image(url=None)
        self.view.render(embed)
        await self.unset_loading_state(i, attachments=[file_] if file_ is not None else [])
