from __future__ import annotations

import asyncio
import io
import itertools
from collections import defaultdict
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, TypeAlias

import enka
import genshin
import hb_data
import pydantic
from discord import ButtonStyle, File
from genshin.models import FullBattlesuit as HonkaiCharacter
from genshin.models import GenshinDetailCharacter as GICharacter
from genshin.models import StarRailDetailCharacter as HSRCharacter
from genshin.models import ZZZPartialAgent as ZZZCharacter
from genshin.models import ZZZSpecialty
from loguru import logger

from hoyo_buddy.constants import (
    AMBR_WEAPON_TYPES,
    CHARACTER_MAX_LEVEL,
    HSR_TEAM_ICON_URL,
    TRAILBLAZER_IDS,
    TRAVELER_IDS,
    UTC_8,
    YATTA_PATH_TO_GPY_PATH,
    contains_traveler_id,
)
from hoyo_buddy.db import HoyoAccount, Settings, draw_locale, get_dyk, get_locale
from hoyo_buddy.db.models.json_file import JSONFile
from hoyo_buddy.draw.main_funcs import (
    draw_gi_characters_card,
    draw_honkai_suits_card,
    draw_hsr_characters_card,
    draw_zzz_bangboos_card,
    draw_zzz_characters_card,
)
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.emojis import (
    BACK,
    FILTER,
    GROUP,
    ZZZ_SPECIALTY_EMOJIS,
    get_gi_element_emoji,
    get_hsr_element_emoji,
    get_hsr_path_emoji,
    get_zzz_element_emoji,
)
from hoyo_buddy.enums import Game, GenshinElement, HSRElement, HSRPath, Locale, ZZZElement
from hoyo_buddy.exceptions import FeatureNotImplementedError, NoCharsFoundError
from hoyo_buddy.hoyo.clients.ambr import AmbrAPIClient
from hoyo_buddy.hoyo.clients.gpy import GenshinClient
from hoyo_buddy.hoyo.clients.yatta import YattaAPIClient
from hoyo_buddy.l10n import EnumStr, LocaleStr
from hoyo_buddy.models import (
    DrawInput,
    UnownedGICharacter,
    UnownedHSRCharacter,
    UnownedZZZCharacter,
)
from hoyo_buddy.ui import (
    Button,
    Label,
    LayoutPaginatorView,
    Modal,
    Page,
    PaginatorSelect,
    PaginatorState,
    Select,
    SelectOption,
    TextInput,
    ToggleButton,
    ToggleUIButton,
)
from hoyo_buddy.utils import get_now

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from discord import Member, User
    from genshin.models import ZZZBaseBangboo

    from hoyo_buddy.types import Interaction


GAME_FOOTERS: Final[dict[Game, tuple[str, ...]]] = {
    Game.GENSHIN: ("hsr.normal_attack", "gi.skill", "gi.burst"),
    Game.STARRAIL: ("hsr.normal_attack", "hsr.skill", "hsr.ultimate", "hsr.talent"),
    Game.ZZZ: ("zzz.basic", "zzz.dodge", "zzz.assist", "zzz.special", "zzz.chain", "zzz.core"),
}


class GIFilter(StrEnum):
    NONE = "none"
    MAX_FRIENDSHIP = "max_friendship"
    NOT_MAX_FRIENDSHIP = "not_max_friendship"


class GISorter(StrEnum):
    ELEMENT = "element"
    LEVEL = "level"
    RARITY = "rarity"
    FRIENDSHIP = "friendship"
    CONSTELLATION = "constellation"


class HSRSorter(StrEnum):
    ELEMENT = "hsr_type"
    PATH = "path"
    RARITY = "rarity"
    LEVEL = "level"
    EIDOLON = "eidolon"


class ZZZSorter(StrEnum):
    ELEMENT = "element"
    SPECIALTY = "speciality"
    FACTION = "faction"
    RARITY = "rarity"
    LEVEL = "level"
    MINDSCAPE_CINEMA = "mindscape_cinema"


class HonkaiSorter(StrEnum):
    LEVEL = "level"
    RARITY = "rarity"


UnownedCharacter: TypeAlias = UnownedGICharacter | UnownedZZZCharacter | UnownedHSRCharacter
Character: TypeAlias = (
    GICharacter | HSRCharacter | UnownedCharacter | ZZZCharacter | HonkaiCharacter
)
Sorter: TypeAlias = GISorter | HSRSorter | ZZZSorter | HonkaiSorter

SORTERS: Final[dict[Game, type[Sorter]]] = {
    Game.GENSHIN: GISorter,
    Game.STARRAIL: HSRSorter,
    Game.ZZZ: ZZZSorter,
    Game.HONKAI: HonkaiSorter,
}
ELEMENT_TYPES: Final[dict[Game, type[GenshinElement | HSRElement | ZZZElement]]] = {
    Game.GENSHIN: GenshinElement,
    Game.STARRAIL: HSRElement,
    Game.ZZZ: ZZZElement,
}


class CharacterFilters(pydantic.BaseModel):
    filter: GIFilter = GIFilter.NONE
    element_filters: list[str] = pydantic.Field(default_factory=list)
    path_filters: list[HSRPath] = pydantic.Field(default_factory=list)
    weapon_type_filters: list[int] = pydantic.Field(default_factory=list)
    speciality_filters: list[ZZZSpecialty] = pydantic.Field(default_factory=list)
    faction_filters: list[str] = pydantic.Field(default_factory=list)
    sorter: str = "level"
    rarities: list[str] = pydantic.Field(default_factory=list)
    show_owned_only: bool = True
    show_max_level_only: bool = False
    show_bangboos: bool = False
    characters_per_page: int = 32


class CharactersState(PaginatorState):
    account_id: int
    filters: CharacterFilters = pydantic.Field(default_factory=CharacterFilters)
    """The filters the controls show, applied when the user goes back from a filter panel."""
    applied_filters: CharacterFilters = pydantic.Field(default_factory=CharacterFilters)
    """The filters the shown characters were picked with, the last ones that matched any."""
    filter_panel: int | None = None
    dyk: str = ""


class CharactersView(LayoutPaginatorView[CharactersState]):
    kind = "characters"
    state_model = CharactersState
    stores_data = True

    def __init__(
        self,
        account: HoyoAccount,
        element_char_counts: defaultdict[str, int],
        path_char_counts: defaultdict[str, int],
        *,
        draw_input: DrawInput,
        author: User | Member,
        locale: Locale,
        sid: str | None = None,
        state: CharactersState | None = None,
        raw_data: dict[str, Any] | None = None,
    ) -> None:
        if state is None:
            state = CharactersState(author_id=author.id, account_id=account.id)
        super().__init__([], state, sid=sid, set_loading_state=True, author=author, locale=locale)
        self.draw_input = draw_input
        self.raw_data: dict[str, Any] = raw_data or {}

        self.account = account
        self.game = account.game

        self.element_char_counts = element_char_counts
        self.path_char_counts = path_char_counts

        self.gi_characters: list[GICharacter | UnownedGICharacter] = []
        self.hsr_characters: list[HSRCharacter | UnownedHSRCharacter] = []
        self.zzz_characters: list[ZZZCharacter | UnownedZZZCharacter] = []
        self.zzz_agent_guides: dict[int, genshin.models.ZZZAgentUpgradeGuide] = {}
        self.honkai_characters: list[HonkaiCharacter] = []
        self.zzz_bangboos: Sequence[ZZZBaseBangboo] | None = None

        self.available_rarities: set[str] = set()

        self._page_files: dict[int, bytes] = {}
        self._characters: Sequence[Character | ZZZBaseBangboo] = []
        self._filter_panels: dict[int, Sequence[Button | Select]] = {}

    @property
    def filters(self) -> CharacterFilters:
        return self.state.filters

    @property
    def element_filters(self) -> list[GenshinElement | HSRElement | ZZZElement]:
        element_type = ELEMENT_TYPES.get(self.game)
        if element_type is None:
            return []
        return [element_type(value) for value in self.filters.element_filters]

    @element_filters.setter
    def element_filters(self, value: list[GenshinElement | HSRElement | ZZZElement]) -> None:
        self.filters.element_filters = [element.value for element in value]

    @property
    def sorter(self) -> Sorter:
        return SORTERS[self.game](self.filters.sorter)

    @sorter.setter
    def sorter(self, value: Sorter) -> None:
        self.filters.sorter = value.value

    @staticmethod
    def make_draw_input(
        i: Interaction, account: HoyoAccount, settings: Settings, locale: Locale
    ) -> DrawInput:
        return DrawInput(
            dark_mode=settings.dark_mode,
            locale=draw_locale(locale, account),
            session=i.client.session,
            filename="characters.webp",
            executor=i.client.executor,
            loop=i.client.loop,
        )

    @classmethod
    async def restore(
        cls, sid: str, state: CharactersState, i: Interaction
    ) -> CharactersView | None:
        raw_data = await cls.load_data(i, sid)
        account = await HoyoAccount.get_or_none(id=state.account_id)
        if raw_data is None or account is None:
            return None
        await HoyoAccount.load_show_uid(account)

        locale = await get_locale(i)
        settings = await Settings.get(user_id=i.user.id)
        view = cls(
            account,
            defaultdict(int, raw_data["element_char_counts"]),
            defaultdict(int, raw_data["path_char_counts"]),
            draw_input=cls.make_draw_input(i, account, settings, locale),
            author=i.user,
            locale=locale,
            sid=sid,
            state=state,
            raw_data=raw_data,
        )
        view._load_data()
        await view._restore_ui()
        return view

    async def _restore_ui(self) -> None:
        # The shown characters come from the applied filters, the controls from the pending ones
        pending = self.state.filters
        self.state.filters = self.state.applied_filters
        try:
            if not self.filters.show_owned_only:
                await self._apply_owned_only()
            self._build_pages()
        finally:
            self.state.filters = pending

        self._add_items()
        if self.state.filter_panel is not None:
            self.open_filter_panel(self.state.filter_panel)
        self._update_button_states()
        self.render(self.pages[self.current_page])

    async def _fetch_raw_data(self) -> dict[str, Any]:
        client = self.account.client
        client.set_lang(self.locale)
        raw: dict[str, Any] = {"characters": None, "zzz_guides": None, "bangboos": None}

        if self.game is Game.GENSHIN:
            raw["characters"] = await client.get_genshin_detailed_characters(
                self.account.uid, raw=True
            )
        elif self.game is Game.STARRAIL:
            raw["characters"] = await client.get_starrail_characters(self.account.uid, raw=True)
        elif self.game is Game.ZZZ:
            raw["characters"] = await client.get_zzz_agents(raw=True)
            agent_ids = [agent["id"] for agent in raw["characters"]["avatar_list"]]
            try:
                raw["zzz_guides"] = await client.get_raw_zzz_agent_upgrade_guides(agent_ids)
            except Exception:
                logger.warning("Failed to fetch ZZZ agent upgrade guides for {}", self.account.uid)
        elif self.game is Game.HONKAI:
            raw["characters"] = await client.get_honkai_battlesuits(self.account.uid, raw=True)

        return raw

    def _load_data(self) -> None:
        characters = self.raw_data["characters"]
        if self.game is Game.GENSHIN:
            self.gi_characters = list(
                genshin.models.GenshinDetailCharacters(**characters).characters
            )
        elif self.game is Game.STARRAIL:
            response = genshin.models.StarRailDetailCharacterResponse(**characters)
            self.hsr_characters = list(response.avatar_list)
        elif self.game is Game.ZZZ:
            self.zzz_characters = [ZZZCharacter(**agent) for agent in characters["avatar_list"]]
            if self.raw_data["zzz_guides"] is not None:
                self.zzz_agent_guides = GenshinClient.parse_zzz_agent_upgrade_guides(
                    self.raw_data["zzz_guides"]
                )
        elif self.game is Game.HONKAI:
            self.honkai_characters = [
                HonkaiCharacter(**item["character"]) for item in characters["characters"]
            ]

        if self.raw_data["bangboos"] is not None:
            self.zzz_bangboos = [
                genshin.models.ZZZBaseBangboo(**bangboo)
                for bangboo in self.raw_data["bangboos"]["list"]
            ]

        self.available_rarities = {
            str(c.rarity)
            for c in self.gi_characters
            + self.hsr_characters
            + self.zzz_characters
            + self.honkai_characters
        }

    async def _apply_owned_only(self) -> None:
        """Remove or add the characters the user doesn't own, per the owned only filter."""
        if self.filters.show_owned_only:
            if self.game is Game.GENSHIN:
                self.gi_characters = [
                    c for c in self.gi_characters if not isinstance(c, UnownedGICharacter)
                ]
            elif self.game is Game.STARRAIL:
                self.hsr_characters = [
                    c for c in self.hsr_characters if not isinstance(c, UnownedHSRCharacter)
                ]
            elif self.game is Game.ZZZ:
                self.zzz_characters = [
                    c for c in self.zzz_characters if not isinstance(c, UnownedZZZCharacter)
                ]

        elif self.game is Game.GENSHIN:
            await self._add_unowned_gi_characters()
        elif self.game is Game.STARRAIL:
            await self._add_unowned_hsr_characters()
        elif self.game is Game.ZZZ:
            await self._add_unowned_zzz_characters()

    async def _add_unowned_gi_characters(self) -> None:
        current_chara_ids = {str(c.id) for c in self.gi_characters if isinstance(c, GICharacter)}

        async with AmbrAPIClient() as client:
            ambr_charas = await client.fetch_characters()

        for chara in ambr_charas:
            if (
                chara.beta
                or contains_traveler_id(chara.id)
                or chara.id in current_chara_ids
                or (chara.release is not None and chara.release.replace(tzinfo=UTC_8) > get_now())
            ):
                continue

            self.gi_characters.append(
                UnownedGICharacter(
                    id=chara.id,
                    rarity=chara.rarity,
                    element=chara.element.name,
                    weapon_type=AMBR_WEAPON_TYPES[chara.weapon_type],
                )
            )

    async def _add_unowned_hsr_characters(self) -> None:
        current_chara_ids = {c.id for c in self.hsr_characters if isinstance(c, HSRCharacter)}

        async with YattaAPIClient() as client:
            yatta_charas = await client.fetch_characters()

        for chara in yatta_charas:
            if (
                chara.beta
                or chara.id in TRAILBLAZER_IDS
                or chara.id in current_chara_ids
                or (
                    chara.release_at is not None
                    and chara.release_at.replace(tzinfo=UTC_8) > get_now()
                )
            ):
                continue

            self.hsr_characters.append(
                UnownedHSRCharacter(
                    id=chara.id,
                    rarity=chara.rarity,
                    element=chara.types.combat_type.name,
                    path=YATTA_PATH_TO_GPY_PATH[chara.types.path_type],
                )
            )

    async def _add_unowned_zzz_characters(self) -> None:
        current_chara_ids = {c.id for c in self.zzz_characters if isinstance(c, ZZZCharacter)}

        async with hb_data.ZZZClient() as client:
            zzz_charas = client.get_characters()

            for chara in zzz_charas:
                if chara.id in current_chara_ids:
                    continue

                self.zzz_characters.append(
                    UnownedZZZCharacter(
                        id=chara.id,
                        rarity=chara.rarity_str,
                        element=genshin.models.ZZZElementType(chara.element.value),
                        specialty=genshin.models.ZZZSpecialty(chara.specialty.value),
                        faction_name=chara.faction_name,
                        banner_icon=f"https://act-webstatic.hoyoverse.com/game_record/zzz/role_vertical_painting/role_vertical_painting_{chara.id}.png",
                    )
                )

    def open_filter_panel(self, number: int) -> None:
        self.rows = [*([item] for item in self._filter_panels[number]), [FilterBackButton()]]
        self.state.filter_panel = number

    async def _get_gi_pc_icons(self) -> dict[str, str]:
        pc_icons: dict[str, str] = await JSONFile.read("pc_icons.json")
        pc_icons.update(
            {str(c.id): c.display_image for c in self.gi_characters if isinstance(c, GICharacter)}
        )

        is_missing = any(str(c.id) not in pc_icons for c in self.gi_characters)
        if is_missing:
            async with AmbrAPIClient() as client:
                ambr_chars = await client.fetch_characters()
                for char in self.gi_characters:
                    if str(char.id) in pc_icons:
                        continue

                    ambr_char = next((c for c in ambr_chars if c.id == str(char.id)), None)
                    if ambr_char is None:
                        continue
                    pc_icons[str(char.id)] = ambr_char.icon

        asyncio.create_task(JSONFile.write("pc_icons.json", pc_icons))
        return pc_icons

    def _apply_gi_filter(
        self, characters: Sequence[GICharacter | UnownedGICharacter]
    ) -> Sequence[GICharacter | UnownedGICharacter]:
        if self.filters.filter is GIFilter.MAX_FRIENDSHIP:
            return [
                c for c in characters if isinstance(c, UnownedGICharacter) or c.friendship == 10
            ]

        if GIFilter.NOT_MAX_FRIENDSHIP is self.filters.filter:
            return [
                c for c in characters if isinstance(c, UnownedGICharacter) or c.friendship != 10
            ]

        return characters

    def _apply_element_filters(
        self, characters: Sequence[GICharacter | HSRCharacter | ZZZCharacter | UnownedCharacter]
    ) -> Sequence[Character]:
        if not self.element_filters:
            return characters

        elements = [element_filter.value.lower() for element_filter in self.element_filters]
        if HSRElement.THUNDER in self.element_filters:
            elements.append("lightning")  # Hoyo seriously can't decide on a name

        result: list[Character] = []
        for character in characters:
            if isinstance(character.element, str):
                element = character.element.lower()
            else:
                element = character.element.name.lower()
            if element in elements:
                result.append(character)

        return result

    def _apply_weapon_type_filters(
        self, characters: Sequence[GICharacter | UnownedGICharacter]
    ) -> Sequence[GICharacter | UnownedGICharacter]:
        if not self.filters.weapon_type_filters:
            return characters

        return [c for c in characters if int(c.weapon_type) in self.filters.weapon_type_filters]

    def _apply_path_filters(
        self, characters: Sequence[HSRCharacter | UnownedHSRCharacter]
    ) -> Sequence[HSRCharacter | UnownedHSRCharacter]:
        if not self.filters.path_filters:
            return characters

        paths = [path_filter.value.lower() for path_filter in self.filters.path_filters]
        return [c for c in characters if c.path.name.lower() in paths]

    def _apply_speciality_filters(
        self, characters: Sequence[ZZZCharacter | UnownedZZZCharacter]
    ) -> Sequence[ZZZCharacter | UnownedZZZCharacter]:
        if not self.filters.speciality_filters:
            return characters

        specialities = [
            speciality_filter.value for speciality_filter in self.filters.speciality_filters
        ]
        return [c for c in characters if c.specialty.value in specialities]

    def _apply_faction_filters(
        self, characters: Sequence[ZZZCharacter | UnownedZZZCharacter]
    ) -> Sequence[ZZZCharacter | UnownedZZZCharacter]:
        if not self.filters.faction_filters:
            return characters

        return [c for c in characters if c.faction_name in self.filters.faction_filters]

    def _apply_gi_sorter(
        self, characters: Sequence[GICharacter | UnownedGICharacter]
    ) -> Sequence[GICharacter | UnownedGICharacter]:
        if self.sorter is GISorter.ELEMENT or self.sorter is HSRSorter.ELEMENT:
            return sorted(characters, key=lambda c: c.element.lower())

        if self.sorter is GISorter.LEVEL or self.sorter is HSRSorter.LEVEL:
            return sorted(characters, key=lambda c: c.level, reverse=True)

        if self.sorter is GISorter.RARITY or self.sorter is HSRSorter.RARITY:
            return sorted(characters, key=lambda c: c.rarity, reverse=True)

        if self.sorter is GISorter.FRIENDSHIP:
            return sorted(characters, key=lambda c: c.friendship, reverse=True)

        return sorted(characters, key=lambda c: c.constellation, reverse=True)

    def _apply_hsr_sorter(
        self, characters: Sequence[HSRCharacter | UnownedHSRCharacter]
    ) -> Sequence[HSRCharacter | UnownedHSRCharacter]:
        if self.sorter is HSRSorter.PATH:
            return sorted(characters, key=lambda c: c.path)

        if self.sorter is HSRSorter.EIDOLON:
            return sorted(characters, key=lambda c: c.rank, reverse=True)

        if self.sorter is HSRSorter.LEVEL:
            return sorted(characters, key=lambda c: c.level, reverse=True)

        if self.sorter is HSRSorter.RARITY:
            return sorted(characters, key=lambda c: c.rarity, reverse=True)

        return sorted(characters, key=lambda c: c.element.lower())

    def _apply_zzz_sorter(
        self, characters: Sequence[ZZZCharacter | UnownedZZZCharacter]
    ) -> Sequence[ZZZCharacter | UnownedZZZCharacter]:
        if self.sorter is ZZZSorter.ELEMENT:
            return sorted(characters, key=lambda c: c.element)

        if self.sorter is ZZZSorter.SPECIALTY:
            return sorted(characters, key=lambda c: c.specialty)

        if self.sorter is ZZZSorter.FACTION:
            return sorted(characters, key=lambda c: c.faction_name)

        if self.sorter is ZZZSorter.LEVEL:
            return sorted(characters, key=lambda c: c.level, reverse=True)

        if self.sorter is ZZZSorter.RARITY:
            return sorted(characters, key=lambda c: c.rarity, reverse=True)

        return sorted(characters, key=lambda c: c.rank, reverse=True)

    def _apply_honkai_sorter(
        self, characters: Sequence[HonkaiCharacter]
    ) -> Sequence[HonkaiCharacter]:
        if self.sorter is HonkaiSorter.LEVEL:
            return sorted(characters, key=lambda c: c.level, reverse=True)

        return sorted(characters, key=lambda c: c.rarity, reverse=True)

    def get_filtered_sorted_characters(self) -> Sequence[Character]:
        if self.game is Game.GENSHIN:
            characters = self._apply_gi_sorter(
                self._apply_element_filters(
                    self._apply_weapon_type_filters(self._apply_gi_filter(self.gi_characters))
                )  # pyright: ignore [reportArgumentType]
            )
        elif self.game is Game.STARRAIL:
            characters = self._apply_hsr_sorter(
                self._apply_element_filters(self._apply_path_filters(self.hsr_characters))  # pyright: ignore [reportArgumentType]
            )
        elif self.game is Game.ZZZ:
            characters = self._apply_zzz_sorter(
                self._apply_element_filters(
                    self._apply_speciality_filters(self._apply_faction_filters(self.zzz_characters))  # pyright: ignore [reportArgumentType]
                )
            )
        elif self.game is Game.HONKAI:
            characters = self._apply_honkai_sorter(self.honkai_characters)
        else:
            raise FeatureNotImplementedError(platform=self.account.platform, game=self.game)

        if self.filters.show_max_level_only:
            max_level = CHARACTER_MAX_LEVEL.get(self.game)
            if max_level is None:
                msg = f"Max level not found for game {self.game}"
                raise KeyError(msg)

            characters = [c for c in characters if c.level == max_level]

        characters = [c for c in characters if str(c.rarity) in self.filters.rarities]

        # sort by rarity descending after filtering
        characters = sorted(characters, key=lambda c: c.rarity, reverse=True)

        if not characters:
            raise NoCharsFoundError

        return characters

    async def _draw_card(self, characters: Sequence[Character | ZZZBaseBangboo]) -> File:
        if self.filters.show_bangboos:
            file_ = await draw_zzz_bangboos_card(
                self.draw_input,
                characters,  # pyright: ignore [reportArgumentType]
            )
        elif self.game is Game.GENSHIN:
            pc_icons = await self._get_gi_pc_icons()

            async with enka.GenshinClient() as client:
                talent_orders: dict[str, list[int]] = {
                    character_id: character_info["SkillOrder"]
                    for character_id, character_info in client._assets.character_data.items()
                }

            file_ = await draw_gi_characters_card(
                self.draw_input,
                characters,  # pyright: ignore [reportArgumentType]
                pc_icons=pc_icons,
                talent_orders=talent_orders,
            )
        elif self.game is Game.STARRAIL:
            pc_icons = {str(c.id): HSR_TEAM_ICON_URL.format(char_id=c.id) for c in characters}
            file_ = await draw_hsr_characters_card(
                self.draw_input,
                characters,  # pyright: ignore [reportArgumentType]
                pc_icons,
            )
        elif self.game is Game.ZZZ:
            file_ = await draw_zzz_characters_card(
                self.draw_input,
                characters,  # pyright: ignore [reportArgumentType]
                self.zzz_agent_guides,
            )
        elif self.game is Game.HONKAI:
            file_ = await draw_honkai_suits_card(
                self.draw_input,
                characters,  # pyright: ignore [reportArgumentType]
            )
        else:
            raise FeatureNotImplementedError(platform=self.account.platform, game=self.game)

        return file_

    def _get_embed(self, char_num: int) -> DefaultEmbed:
        embed = DefaultEmbed(self.locale, title=LocaleStr(key="characters.embed.title"))
        embed.set_image(url="attachment://characters.webp")
        embed.add_acc_info(self.account)

        if self.game is Game.HONKAI:
            return embed

        if self.filters.filter in {GIFilter.MAX_FRIENDSHIP, GIFilter.NOT_MAX_FRIENDSHIP}:
            total_chars = (
                sum(
                    1
                    for c in self.gi_characters
                    if GenshinElement(c.element.title()) in self.element_filters
                )
                if self.element_filters
                else len(self.gi_characters)
            )
            if self.filters.filter is GIFilter.MAX_FRIENDSHIP:
                embed.add_field(
                    name=LocaleStr(
                        key="characters.embed.element_max_friendship",
                        element=[EnumStr(element) for element in self.element_filters],
                    )
                    if self.element_filters
                    else LocaleStr(key="characters.embed.max_friendship"),
                    value=f"{char_num}/{total_chars}",
                    inline=False,
                )
            else:
                embed.add_field(
                    name=LocaleStr(
                        key="characters.embed.element_not_max_friendship",
                        element=[EnumStr(element) for element in self.element_filters],
                    )
                    if self.element_filters
                    else LocaleStr(key="characters.embed.not_max_friendship"),
                    value=f"{char_num}/{total_chars}",
                    inline=False,
                )

        if self.element_filters and self.filters.filter is GIFilter.NONE:
            total_chars = sum(
                self.element_char_counts[element.value.lower()] for element in self.element_filters
            )
            embed.add_field(
                name=LocaleStr(
                    key="characters.embed.filter_text",
                    filter=[EnumStr(element) for element in self.element_filters],
                ),
                value=f"{char_num}/{total_chars}",
                inline=False,
            )

        if self.filters.path_filters and self.filters.filter is GIFilter.NONE:
            total_chars = sum(
                self.path_char_counts.get(path.name.lower(), 0)
                for path in self.filters.path_filters
            )
            embed.add_field(
                name=LocaleStr(
                    key="characters.embed.filter_text",
                    filter=[EnumStr(path) for path in self.filters.path_filters],
                ),
                value=f"{char_num}/{total_chars}",
                inline=False,
            )

        if (
            self.filters.filter is GIFilter.NONE
            and not self.element_filters
            and not self.filters.path_filters
            and not self.filters.speciality_filters
            and not self.filters.faction_filters
        ):
            total_chars = sum(self.element_char_counts.values())
            embed.add_field(
                name=LocaleStr(
                    key="characters_embed_max_level_characters"
                    if self.filters.show_max_level_only
                    else "characters.embed.owned_characters"
                ),
                value=f"{char_num}/{total_chars}",
                inline=False,
            )

        if self.game in GAME_FOOTERS:
            footer = LocaleStr(
                key="characters.level_order.footer",
                order=[LocaleStr(key=key) for key in GAME_FOOTERS[self.game]],
            ).translate(self.locale)
            if self.game in {Game.STARRAIL, Game.ZZZ}:
                footer += "\n" + LocaleStr(key="characters.extra_detail.footer").translate(
                    self.locale
                )
            embed.set_footer(text=footer)

        return embed

    def _get_bangboo_embed(self, bangboo_num: int) -> DefaultEmbed:
        embed = DefaultEmbed(self.locale, title=LocaleStr(key="bangboo", mi18n_game=Game.ZZZ))
        embed.set_image(url="attachment://characters.webp")
        embed.add_acc_info(self.account)
        embed.add_field(
            name=LocaleStr(key="buddy_num", mi18n_game=Game.ZZZ), value=str(bangboo_num)
        )
        return embed

    def _add_items(self) -> None:
        if self.filters.show_bangboos:
            self.rows = [
                [
                    CharactersPerPageButton(self.filters.characters_per_page),
                    BangbooViewButton(show_bangboos=True),
                ],
                [ToggleUIButton()],
            ]
            return

        items: list[Select | Button] = [
            RarityFilterSelector(self.available_rarities, self.filters.rarities)
        ]

        if self.game is Game.GENSHIN:
            options = WeaponTypeFilter.generate_options(
                {
                    1: "genshin_weapon_type_name_sword_one_hand",
                    11: "genshin_weapon_type_name_claymore",
                    10: "genshin_weapon_type_name_catalyst",
                    12: "genshin_weapon_type_name_bow",
                    13: "genshin_weapon_type_name_pole",
                }
            )
            items.extend(
                [
                    GIFilterSelector(self.filters.filter),
                    ElementFilterSelector(GenshinElement, self.element_filters),
                    WeaponTypeFilter(options),
                ]
            )
        elif self.game is Game.STARRAIL:
            items.extend(
                [
                    ElementFilterSelector(HSRElement, self.element_filters),
                    PathFilterSelector(self.filters.path_filters),
                ]
            )
        elif self.game is Game.ZZZ:
            items.extend(
                [
                    ElementFilterSelector(ZZZElement, self.element_filters),
                    SpecialtyFilterSelector(self.zzz_characters, self.filters.speciality_filters),
                    FactionFilterSelector(self.zzz_characters, self.filters.faction_filters),
                ]
            )

        self._filter_panels = dict(enumerate(itertools.batched(items, 4), 1))
        filter_buttons = [FilterButton(number) for number in self._filter_panels]

        toggles: list[Button | Select] = []
        if self.game in {Game.GENSHIN, Game.STARRAIL, Game.ZZZ}:
            toggles.append(ShowOwnedOnly(current_toggle=self.filters.show_owned_only))
        toggles.append(ShowMaxLevelOnly(current_toggle=self.filters.show_max_level_only))

        first_row: list[Button | Select] = [
            *filter_buttons,
            CharactersPerPageButton(self.filters.characters_per_page),
        ]
        if self.game is Game.ZZZ:
            first_row.append(BangbooViewButton(show_bangboos=False))

        self.rows = [
            first_row,
            toggles,
            [SorterSelector(self.sorter, self.game)],
            [ToggleUIButton()],
        ]

    def _set_pages(
        self, characters: Sequence[Character | ZZZBaseBangboo], *, embed: DefaultEmbed
    ) -> None:
        page_num = len(list(itertools.batched(characters, self.filters.characters_per_page)))
        self.pages = [Page(content=self.state.dyk, embed=embed) for _ in range(page_num)]

    async def _create_file(self) -> File:
        cached = self._page_files.get(self._current_page)
        if cached is not None:
            return File(io.BytesIO(cached), filename=self.draw_input.filename)

        chunked_chars = list(itertools.batched(self._characters, self.filters.characters_per_page))
        chars = chunked_chars[self._current_page]
        file_ = await self._draw_card(chars)

        data = file_.fp.read()
        self._page_files[self._current_page] = data
        return File(io.BytesIO(data), filename=self.draw_input.filename)

    async def start(self, i: Interaction) -> None:
        self.state.dyk = await get_dyk(i)
        self.raw_data = await self._fetch_raw_data()
        self._load_data()

        if self.game is Game.GENSHIN:
            # Find traveler element and add 1 to the element char count
            for character in self.gi_characters:
                if (
                    character.id in TRAVELER_IDS
                    and character.element.lower()
                    in self.element_char_counts  # Prevent KeyError caused by 'None' element traveler
                ):
                    self.element_char_counts[character.element.lower()] += 1
                    break

        elif self.game is Game.STARRAIL:
            # Find traiblazer element and path and add 1 to the count
            for character in self.hsr_characters:
                if character.id in TRAILBLAZER_IDS:
                    self.element_char_counts[character.element.lower()] += 1
                    self.path_char_counts[character.path.name.lower()] += 1
                    break

        self.raw_data["element_char_counts"] = dict(self.element_char_counts)
        self.raw_data["path_char_counts"] = dict(self.path_char_counts)
        self.filters.rarities = list(self.available_rarities.copy())
        await self.save_data(i, self.raw_data)
        await self.update(i)

    def _build_pages(self) -> None:
        if self.filters.show_bangboos and self.zzz_bangboos is not None:
            if not self.zzz_bangboos:
                raise NoCharsFoundError

            self._characters = self.zzz_bangboos
            embed = self._get_bangboo_embed(len(self.zzz_bangboos))
        else:
            characters = self.get_filtered_sorted_characters()
            self._characters = characters
            embed = self._get_embed(
                len([c for c in characters if not isinstance(c, UnownedCharacter)])
            )
        self._set_pages(self._characters, embed=embed)

    async def update(self, i: Interaction) -> None:
        self._page_files.clear()
        self._build_pages()
        self.state.applied_filters = self.filters.model_copy(deep=True)
        self.state.filter_panel = None
        self._add_items()
        self.current_page = 0
        await super().start(i)


class GIFilterSelector(Select[CharactersView]):
    def __init__(self, current: GIFilter) -> None:
        options = [
            SelectOption(
                label=LocaleStr(key="characters.filter.none"),
                value=GIFilter.NONE,
                default=current == GIFilter.NONE,
            ),
            SelectOption(
                label=LocaleStr(key="characters.filter.max_friendship"),
                value=GIFilter.MAX_FRIENDSHIP,
                default=current == GIFilter.MAX_FRIENDSHIP,
            ),
            SelectOption(
                label=LocaleStr(key="characters.filter.not_max_friendship"),
                value=GIFilter.NOT_MAX_FRIENDSHIP,
                default=current == GIFilter.NOT_MAX_FRIENDSHIP,
            ),
        ]
        super().__init__(
            placeholder=LocaleStr(key="characters.filter.placeholder"),
            custom_id="characters_gi_filter",
            options=options,
            min_values=0,
        )

    async def callback(self, i: Interaction) -> None:
        self.view.filters.filter = GIFilter(self.values[0]) if self.values else GIFilter.NONE
        await i.response.defer()


class ElementFilterSelector(Select[CharactersView]):
    def __init__(
        self,
        elements: Iterable[GenshinElement | HSRElement | ZZZElement],
        current: list[GenshinElement | HSRElement | ZZZElement],
    ) -> None:
        def get_element_emoji(element: GenshinElement | HSRElement | ZZZElement) -> str:
            if isinstance(element, GenshinElement):
                return get_gi_element_emoji(element)
            if isinstance(element, HSRElement):
                return get_hsr_element_emoji(element)
            return get_zzz_element_emoji(element)

        options = [
            SelectOption(
                label=EnumStr(element),
                value=element.value,
                emoji=get_element_emoji(element),
                default=element in current,
            )
            for element in elements
        ]
        super().__init__(
            placeholder=LocaleStr(key="characters.filter.element.placeholder"),
            custom_id="characters_element_filter",
            options=options,
            max_values=len(options),
            min_values=0,
        )

    async def callback(self, i: Interaction) -> None:
        if self.view.game not in ELEMENT_TYPES:
            msg = f"Element type not found for game {self.view.game}"
            raise KeyError(msg)

        element_type = ELEMENT_TYPES[self.view.game]
        self.view.element_filters = [element_type(value) for value in self.values]
        await i.response.defer()


class PathFilterSelector(Select[CharactersView]):
    def __init__(self, current: list[HSRPath]) -> None:
        options = [
            SelectOption(
                label=EnumStr(path),
                value=path.value,
                emoji=get_hsr_path_emoji(path),
                default=path in current,
            )
            for path in HSRPath
        ]
        super().__init__(
            placeholder=LocaleStr(key="characters.filter.path.placeholder"),
            custom_id="characters_path_filter",
            options=options,
            max_values=len(options),
            min_values=0,
        )

    async def callback(self, i: Interaction) -> None:
        self.view.filters.path_filters = [HSRPath(value) for value in self.values]
        await i.response.defer()


class SpecialtyFilterSelector(Select[CharactersView]):
    def __init__(
        self, characters: Sequence[ZZZCharacter | UnownedZZZCharacter], current: list[ZZZSpecialty]
    ) -> None:
        specialty_names = {
            ZZZSpecialty.ANOMALY: "ProfessionName_ElementAbnormal",
            ZZZSpecialty.ATTACK: "ProfessionName_PowerfulAttack",
            ZZZSpecialty.DEFENSE: "ProfessionName_Defence",
            ZZZSpecialty.STUN: "ProfessionName_BreakStun",
            ZZZSpecialty.SUPPORT: "ProfessionName_Support",
            ZZZSpecialty.RUPTURE: "ProfessionName_Rupture",
            ZZZSpecialty.ARMORER: "ProfessionName_Armorer",
        }
        options = [
            SelectOption(
                label=LocaleStr(key=specialty_names[speciality], data_game=Game.ZZZ),
                value=str(speciality),
                emoji=ZZZ_SPECIALTY_EMOJIS[speciality],
                default=speciality in current,
            )
            for speciality in {character.specialty for character in characters}
        ]
        super().__init__(
            placeholder=LocaleStr(key="characters.filter.specialty.placeholder"),
            custom_id="characters_specialty_filter",
            options=options,
            max_values=len(options),
            min_values=0,
        )

    async def callback(self, i: Interaction) -> None:
        self.view.filters.speciality_filters = [ZZZSpecialty(int(value)) for value in self.values]
        await i.response.defer()


class FactionFilterSelector(PaginatorSelect[CharactersView]):
    def __init__(
        self, characters: Sequence[ZZZCharacter | UnownedZZZCharacter], current: list[str]
    ) -> None:
        factions = sorted(
            {character.faction_name for character in characters if character.faction_name}
        )
        options = [
            SelectOption(label=faction, value=faction, default=faction in current)
            for faction in factions
        ]
        super().__init__(
            options,
            placeholder=LocaleStr(key="characters.filter.faction.placeholder"),
            custom_id="characters_faction_filter",
            max_values=len(options),
            min_values=0,
        )

    async def callback(self, i: Interaction) -> None:
        changed = self.update_page()
        self.view.filters.faction_filters = self.selected_values

        if changed:
            await i.response.edit_message(view=self.view)
        else:
            self.update_options_defaults()
            await i.response.defer()


class SorterSelector(Select[CharactersView]):
    def __init__(self, current: Sorter, game: Game) -> None:
        if game not in SORTERS:
            msg = f"Sorter not found for game {game}"
            raise KeyError(msg)

        self._game = game
        self._sorter = SORTERS[game]

        super().__init__(
            placeholder=LocaleStr(key="characters.sorter.placeholder"),
            custom_id="characters_sorter",
            options=[
                SelectOption(
                    label=LocaleStr(key=f"characters.sorter.{sorter.value}"),
                    value=sorter.value,
                    default=sorter == current,
                )
                for sorter in self._sorter
            ],
        )

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        self.view.sorter = self._sorter(self.values[0])
        await self.view.update(i)


class ShowOwnedOnly(ToggleButton[CharactersView]):
    def __init__(self, *, current_toggle: bool) -> None:
        super().__init__(
            current_toggle=current_toggle,
            toggle_label=LocaleStr(key="characters.show_owned_only"),
            custom_id="characters_owned_only",
            row=2,
        )

    async def callback(self, i: Interaction) -> None:
        await super().callback(i, edit=False)
        await self.set_loading_state(i)
        self.view.filters.show_owned_only = self.current_toggle
        await self.view._apply_owned_only()
        await self.view.update(i)


class ShowMaxLevelOnly(ToggleButton[CharactersView]):
    def __init__(self, *, current_toggle: bool) -> None:
        super().__init__(
            current_toggle=current_toggle,
            toggle_label=LocaleStr(key="characters_view_show_max_level_only"),
            custom_id="characters_max_level_only",
            row=2,
        )

    async def callback(self, i: Interaction) -> None:
        await super().callback(i, edit=False)
        await self.set_loading_state(i)
        self.view.filters.show_max_level_only = self.current_toggle
        await self.view.update(i)


class BangbooViewButton(Button[CharactersView]):
    def __init__(self, *, show_bangboos: bool) -> None:
        super().__init__(
            label=LocaleStr(key="agent", mi18n_game=Game.ZZZ)
            if show_bangboos
            else LocaleStr(key="bangboo", mi18n_game=Game.ZZZ),
            style=ButtonStyle.blurple,
            custom_id="characters_bangboos",
            row=1,
        )

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        view = self.view
        view.filters.show_bangboos = not view.filters.show_bangboos
        if view.filters.show_bangboos and view.zzz_bangboos is None:
            view.raw_data["bangboos"] = await view.account.client.get_bangboos(raw=True)
            await view.save_data(i, view.raw_data)
            view._load_data()
        await view.update(i)


class RarityFilterSelector(Select[CharactersView]):
    def __init__(self, rarities: set[str], current: list[str]) -> None:
        options = [
            SelectOption(label=str(rarity), value=str(rarity), default=rarity in current)
            for rarity in sorted(rarities, reverse=True)
        ]
        super().__init__(
            placeholder=LocaleStr(key="characters.filter.rarity.placeholder"),
            custom_id="characters_rarity_filter",
            options=options,
            max_values=len(options),
        )

    async def callback(self, i: Interaction) -> None:
        self.view.filters.rarities = self.values
        await i.response.defer()


class WeaponTypeFilter(Select[CharactersView]):
    def __init__(self, options: list[SelectOption]) -> None:
        super().__init__(
            placeholder=LocaleStr(key="weapon_type_filter_placeholder"),
            custom_id="characters_weapon_type_filter",
            options=options,
            max_values=len(options),
        )

    @staticmethod
    def generate_options(types: dict[int, str]) -> list[SelectOption]:
        return [
            SelectOption(label=LocaleStr(key=mi18n_key, mi18n_game=Game.GENSHIN), value=str(type_))
            for type_, mi18n_key in types.items()
        ]

    async def callback(self, i: Interaction) -> None:
        self.view.filters.weapon_type_filters = [int(value) for value in self.values]
        await i.response.defer()


class FilterBackButton(Button[CharactersView]):
    def __init__(self) -> None:
        super().__init__(emoji=BACK, custom_id="characters_filter_back")

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        await self.view.update(i)


class FilterButton(Button[CharactersView]):
    def __init__(self, number: int) -> None:
        super().__init__(
            label=LocaleStr(key="gacha_view_filter_button_label"),
            style=ButtonStyle.blurple,
            emoji=FILTER,
            custom_id=f"characters_filter_{number}",
            row=1,
        )
        self.number = number

    async def callback(self, i: Interaction) -> None:
        view = self.view
        view.open_filter_panel(self.number)
        view.render(view.pages[view.current_page])
        await i.response.edit_message(view=view)


class CharactersPerPageModal(Modal):
    num: Label[TextInput] = Label(
        text=LocaleStr(key="characters_per_page_num_label"),
        component=TextInput(is_digit=True, min_value=1),
    )

    def __init__(self, current_num: int, total_num: int) -> None:
        super().__init__(title=LocaleStr(key="characters_per_page_modal_title"))
        self.num.default = str(current_num)
        self.num.max_value = total_num


class CharactersPerPageButton(Button[CharactersView]):
    def __init__(self, current_num: int) -> None:
        super().__init__(
            label=LocaleStr(key="characters_per_page_button_label", num=current_num),
            style=ButtonStyle.blurple,
            custom_id="characters_per_page",
            row=1,
            emoji=GROUP,
        )

    async def callback(self, i: Interaction) -> None:
        total = (
            len(self.view.zzz_bangboos)
            if self.view.filters.show_bangboos and self.view.zzz_bangboos is not None
            else len(self.view.get_filtered_sorted_characters())
        )
        modal = CharactersPerPageModal(self.view.filters.characters_per_page, total)
        modal.translate(self.view.locale)
        await i.response.send_modal(modal)

        timed_out = await modal.wait()
        if timed_out:
            return

        await self.set_loading_state(i)
        self.view.filters.characters_per_page = int(modal.num.value)
        await self.view.update(i)
