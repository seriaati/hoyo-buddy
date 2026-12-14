from __future__ import annotations

import contextlib
from collections import defaultdict
from itertools import starmap
from typing import TYPE_CHECKING, Any, TypeAlias, cast

import discord
import genshin
import hakushin
import pydantic
from ambr.utils import remove_html_tags
from genshin.models import (
    AnnihilationSimulacrum,
    AnomalyRecord,
    ChallengeBuff,
    DeadlyAssault,
    DeadlyAssaultBuff,
    HardChallenge,
    ImgTheaterData,
    LabyrinthSummary,
    ShiyuDefense,
    ShiyuDefenseV2,
    SpiralAbyss,
    StarRailAPCShadow,
    StarRailChallenge,
    StarRailPureFiction,
    TheaterBuff,
)
from loguru import logger

from hoyo_buddy import ui
from hoyo_buddy.bot.error_handler import get_error_embed
from hoyo_buddy.constants import (
    GAME_CHALLENGE_TYPES,
    HOYO_LANG_TO_LOCALE,
    TRAVELER_IDS,
    locale_to_hakushin_lang,
)
from hoyo_buddy.db import ChallengeHistory, HoyoAccount, Settings, draw_locale, get_dyk, get_locale
from hoyo_buddy.draw import main_funcs as draw_funcs
from hoyo_buddy.draw.funcs.hoyo.zzz.labyrinth import get_page_count as get_labyrinth_page_count
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.enums import ChallengeType, Game
from hoyo_buddy.exceptions import NoChallengeDataError
from hoyo_buddy.l10n import EnumStr, LocaleStr
from hoyo_buddy.models import DrawInput
from hoyo_buddy.types import Challenge, ChallengeWithBuff, HardChallengeMode
from hoyo_buddy.ui import (
    Button,
    ClassicSessionView,
    LayoutPaginatorView,
    Page,
    PaginatorState,
    Select,
    SelectOption,
    SessionState,
    ToggleButton,
)
from hoyo_buddy.ui.discord.select import PaginatorSelect
from hoyo_buddy.utils import blur_uid, ephemeral, get_floor_difficulty

if TYPE_CHECKING:
    import asyncio
    import concurrent.futures
    import datetime
    from collections.abc import Mapping, Sequence

    import aiohttp
    from discord import File, Member, User
    from genshin.models import Character as GICharacter
    from genshin.models import StarRailChallengeSeason

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Buff, ChallengeWithLang, Interaction

ShowUIDChallenge: TypeAlias = (
    SpiralAbyss
    | ImgTheaterData
    | ShiyuDefense
    | ShiyuDefenseV2
    | DeadlyAssault
    | AnnihilationSimulacrum
    | LabyrinthSummary
    | HardChallenge
    | StarRailChallenge
    | StarRailPureFiction
    | StarRailAPCShadow
    | AnomalyRecord
)


class BuffState(SessionState):
    uid: int
    challenge_type: ChallengeType
    season_id: int
    buff: str | None = None
    """Name of the selected buff, None for the first one."""


class BuffView(ClassicSessionView[BuffState]):
    kind = "challenge_buffs"
    state_model = BuffState

    def __init__(
        self,
        challenge: ChallengeWithBuff,
        season: StarRailChallengeSeason | None,
        state: BuffState,
        *,
        author: User | Member,
        locale: Locale,
        sid: str | None = None,
    ) -> None:
        super().__init__(state, sid=sid, author=author, locale=locale)
        self._challenge = challenge
        self._season = season
        self.buffs, self._buff_usage = self.calc_buff_usage()
        self.add_item(BuffSelector(list(self.buffs.values()), state.buff))

    @classmethod
    async def restore(cls, sid: str, state: BuffState, i: Interaction) -> BuffView | None:
        history = await ChallengeHistory.get_or_none(
            uid=state.uid, challenge_type=state.challenge_type, season_id=state.season_id
        )
        if history is None:
            return None
        challenge = history.parsed_data
        if not isinstance(challenge, ChallengeWithBuff):
            return None

        season = (
            next((s for s in challenge.seasons if s.id == state.season_id), None)
            if isinstance(challenge, StarRailPureFiction | StarRailAPCShadow)
            else None
        )
        return cls(challenge, season, state, author=i.user, locale=await get_locale(i), sid=sid)

    def get_buff_embed(self, buff: Buff, floors: str) -> DefaultEmbed:
        embed = DefaultEmbed(
            self.locale, title=buff.name, description=remove_html_tags(buff.description)
        )
        embed.add_field(name=LocaleStr(key="challenge_view.buff_used_in"), value=floors)

        if isinstance(buff, ChallengeBuff | TheaterBuff | DeadlyAssaultBuff):
            embed.set_thumbnail(url=buff.icon)

        return embed

    def calc_buff_usage(self) -> tuple[dict[str, Buff], defaultdict[str, list[str]]]:
        buffs: dict[str, Buff] = {}  # Buff name to buff object
        buff_usage: defaultdict[str, list[str]] = defaultdict(list)  # Buff name to floor names

        if isinstance(self._challenge, StarRailPureFiction | StarRailAPCShadow):
            assert self._season is not None

            for floor in reversed(self._challenge.floors):
                n1_buff = floor.node_1.buff if floor.node_1 is not None else None
                if n1_buff is not None:
                    team_str = LocaleStr(key="challenge_view.team", team=1).translate(self.locale)

                    floor_name = get_floor_difficulty(floor.name, self._season.name)
                    buff_usage[n1_buff.name].append(f"{floor_name} ({team_str})")
                    if n1_buff.name not in buffs:
                        buffs[n1_buff.name] = n1_buff

                n2_buff = floor.node_2.buff if floor.node_2 is not None else None
                if n2_buff is not None:
                    team_str = LocaleStr(key="challenge_view.team", team=2).translate(self.locale)

                    floor_name = get_floor_difficulty(floor.name, self._season.name)
                    buff_usage[n2_buff.name].append(f"{floor_name} ({team_str})")
                    if n2_buff.name not in buffs:
                        buffs[n2_buff.name] = n2_buff
        elif isinstance(self._challenge, ShiyuDefense):
            for floor in reversed(self._challenge.floors):
                for buff in floor.buffs:
                    floor_name = LocaleStr(key=f"shiyu_{floor.index}_frontier").translate(
                        self.locale
                    )
                    buff_usage[buff.name].append(floor_name)
                    if buff.name not in buffs:
                        buffs[buff.name] = buff
        elif isinstance(self._challenge, DeadlyAssault):
            for challenge in self._challenge.challenges:
                for buff in challenge.buffs:
                    buff_usage[buff.name].append(challenge.boss.name)
                    if buff.name not in buffs:
                        buffs[buff.name] = buff
        elif isinstance(self._challenge, AnomalyRecord):
            record = self._challenge.boss_record
            if record is not None:
                buff = record.buff
                boss = self._challenge.boss
                floor_name = boss.game_mode_name
                buff_usage[buff.name].append(floor_name)
                if buff.name not in buffs:
                    buffs[buff.name] = buff
        else:
            for act in reversed(self._challenge.acts):
                act_buffs = list(act.wondroud_booms) + list(act.mystery_caches)
                for buff in act_buffs:
                    act_name = LocaleStr(
                        key="role_combat_round_count", mi18n_game=Game.GENSHIN, n=act.round_id
                    ).translate(self.locale)
                    buff_usage[buff.name].append(act_name)
                    if buff.name not in buffs:
                        buffs[buff.name] = buff

        return buffs, buff_usage


class BuffSelector(Select[BuffView]):
    def __init__(self, buffs: list[Buff], selected: str | None) -> None:
        super().__init__(
            placeholder=LocaleStr(key="challenge_view.buff_select.placeholder"),
            options=[
                SelectOption(
                    label=buff.name,
                    description=remove_html_tags(buff.description)[:100],
                    value=buff.name,
                    default=buff.name == (selected or buffs[0].name),
                )
                for buff in buffs
            ],
            custom_id="challenge_buffs.buff_select",
        )

    async def callback(self, i: Interaction) -> None:
        buff = self.view.buffs[self.values[0]]
        self.view.state.buff = buff.name
        embed = self.view.get_buff_embed(buff, ", ".join(self.view._buff_usage[buff.name]))
        self.update_options_defaults()
        await i.response.edit_message(embed=embed, view=self.view)


class ChallengeState(SessionState):
    account_id: int
    dark_mode: bool
    challenge_type: ChallengeType
    phase_type: ChallengeType
    """Challenge type whose seasons the phase select lists, behind challenge_type after a
    switch to a type without data."""
    has_mode_buttons: bool
    hard_challenge_mode: HardChallengeMode = "single"
    season_ids: dict[ChallengeType, int] = pydantic.Field(default_factory=dict)
    """The user's selected season ID for a challenge type"""
    agent_ranks: dict[int, int] = pydantic.Field(default_factory=dict)
    error_type: ChallengeType | None = None
    """Challenge type of the no data error shown in place of the card."""
    view_buffs_disabled: bool = True
    view_collection_disabled: bool = True
    show_uid_disabled: bool = False
    dyk: str = ""


class ChallengeView(ui.SessionView[ChallengeState]):
    kind = "challenge"
    state_model = ChallengeState
    stores_data = True

    def __init__(
        self,
        account: HoyoAccount,
        dark_mode: bool,
        challenge_type: ChallengeType,
        *,
        author: User | Member,
        locale: Locale,
        sid: str | None = None,
        state: ChallengeState | None = None,
    ) -> None:
        if state is None:
            state = ChallengeState(
                author_id=author.id,
                account_id=account.id,
                dark_mode=dark_mode,
                challenge_type=challenge_type,
                phase_type=challenge_type,
                has_mode_buttons=challenge_type is ChallengeType.HARD_CHALLENGE,
            )
        super().__init__(state, sid=sid, author=author, locale=locale)

        self.account = account
        self.challenge_cache: defaultdict[ChallengeType, dict[int, ChallengeWithLang]] = (
            defaultdict(dict)
        )
        """Cache of challenges for each season ID and challange type"""

        self.characters: Sequence[GICharacter] = []
        self._raw_characters: Mapping[str, Any] | None = None
        self.uid = account.uid
        self._rows: list[list[Button | Select]] = []

    @classmethod
    async def restore(cls, sid: str, state: ChallengeState, i: Interaction) -> ChallengeView | None:
        data = await cls.load_data(i, sid)
        account = await HoyoAccount.get_or_none(id=state.account_id)
        if data is None or account is None:
            return None
        await HoyoAccount.load_show_uid(account)

        view = cls(
            account,
            state.dark_mode,
            state.challenge_type,
            author=i.user,
            locale=await get_locale(i),
            sid=sid,
            state=state,
        )
        view._raw_characters = data["characters"]
        if view._raw_characters is not None:
            view.characters = [
                genshin.models.Character(**chara) for chara in view._raw_characters["list"]
            ]

        histories = await view._load_histories(state.phase_type)
        if not histories:
            return None
        view._restore_ui(histories)
        return view

    def _restore_ui(self, histories: Sequence[ChallengeHistory]) -> None:
        embed: discord.Embed = self.card_embed
        if self.state.error_type is not None:
            embed, _ = get_error_embed(NoChallengeDataError(self.state.error_type), self.locale)
        self._add_items()
        self.render(embed)

        phase_select: PhaseSelect = self.get_item("challenge_view.phase_select")
        phase_select.set_options(histories)
        phase_select.translate(self.locale)

        buff_button: ViewBuffs = self.get_item("challenge_view.view_buffs")
        buff_button.disabled = self.state.view_buffs_disabled
        show_uid_button: ShowUID = self.get_item("challenge_view.show_uid")
        show_uid_button.disabled = self.state.show_uid_disabled
        if self.account.game is Game.ZZZ:
            collection_button: ViewCollection = self.get_item("challenge_view.view_collection")
            collection_button.disabled = self.state.view_collection_disabled

        if self.state.has_mode_buttons:
            single_button: HardChallengeModeSingle = self.get_item("hard_challenge_mode_single")
            multi_button: HardChallengeModeMulti = self.get_item("hard_challenge_mode_multi")
            is_single = self.hard_challenge_mode == "single"
            single_button.style = (
                discord.ButtonStyle.blurple if is_single else discord.ButtonStyle.gray
            )
            multi_button.style = (
                discord.ButtonStyle.gray if is_single else discord.ButtonStyle.blurple
            )

    async def save(self, i: Interaction) -> None:
        # The buttons' states can't be recomputed on restore: switching to a challenge type
        # without data leaves them as they were for the previous type
        buff_button: ViewBuffs = self.get_item("challenge_view.view_buffs")
        self.state.view_buffs_disabled = buff_button.disabled
        show_uid_button: ShowUID = self.get_item("challenge_view.show_uid")
        self.state.show_uid_disabled = show_uid_button.disabled
        if self.account.game is Game.ZZZ:
            collection_button: ViewCollection = self.get_item("challenge_view.view_collection")
            self.state.view_collection_disabled = collection_button.disabled
        await super().save(i)

    @property
    def challenge_type(self) -> ChallengeType:
        return self.state.challenge_type

    @challenge_type.setter
    def challenge_type(self, value: ChallengeType) -> None:
        self.state.challenge_type = value

    @property
    def hard_challenge_mode(self) -> HardChallengeMode:
        return self.state.hard_challenge_mode

    @hard_challenge_mode.setter
    def hard_challenge_mode(self, value: HardChallengeMode) -> None:
        self.state.hard_challenge_mode = value

    @property
    def challenge(self) -> ChallengeWithLang | None:
        if self.challenge_type not in self.state.season_ids:
            return None
        return self.challenge_cache[self.challenge_type].get(self.season_id)

    @property
    def season_id(self) -> int:
        return self.state.season_ids[self.challenge_type]

    @season_id.setter
    def season_id(self, value: int) -> None:
        self.state.season_ids[self.challenge_type] = value

    @staticmethod
    def _get_season_id(challenge: Challenge, *, previous: bool) -> int:
        if isinstance(challenge, SpiralAbyss):
            return challenge.season
        if isinstance(challenge, ImgTheaterData):
            return challenge.schedule.id
        if isinstance(challenge, (ShiyuDefense, ShiyuDefenseV2)):
            return challenge.schedule_id
        if isinstance(challenge, DeadlyAssault):
            return challenge.id
        if isinstance(challenge, AnnihilationSimulacrum):
            # The API has no season ID, the season's start date stands in for it
            start_time = cast("datetime.datetime", challenge.start_time)
            return int(f"{start_time:%Y%m%d}")
        if isinstance(challenge, HardChallenge | AnomalyRecord | LabyrinthSummary):
            return challenge.season.id

        index = 1 if previous else 0
        return challenge.seasons[index].id

    async def _fetch_img_theater_raw_data(self, client: genshin.Client) -> None:
        raw_ = await client.get_imaginarium_theater(self.account.uid, raw=True)
        datas: list[dict[str, Any]] = raw_.get("data", [])
        if not datas:
            raise NoChallengeDataError(ChallengeType.IMG_THEATER)

        # Organize data by start time
        data_by_date: defaultdict[int, list[dict[str, Any]]] = defaultdict(list)
        for data in datas:
            start: int = data["schedule"]["start_time"]
            data_by_date[start].append(data)

        for datas in data_by_date.values():
            most_difficult = max(datas, key=lambda d: d["stat"]["difficulty_id"])
            await self._validate_and_save_challenge_data(
                most_difficult, previous=False, lang=client.lang
            )

    async def _fetch_hard_challenge_raw_data(self, client: genshin.Client) -> None:
        datas = await client.get_stygian_onslaught(self.account.uid, raw=True)
        for data in datas:
            if data["schedule"]["schedule_id"] == "0":
                continue
            await self._validate_and_save_challenge_data(data, previous=False, lang=client.lang)

    async def _fetch_anomaly_arbitration_raw_data(self, client: genshin.Client) -> None:
        raw = await client.get_anomaly_arbitration(self.account.uid, previous=False, raw=True)
        records = raw.get("challenge_peak_records", [])
        if not records:
            raise NoChallengeDataError(ChallengeType.ANOMALY)

        for record in records:
            await self._validate_and_save_challenge_data(record, previous=False, lang=client.lang)

    async def _fetch_data(self) -> None:
        # The type's challenges are loaded from ChallengeHistory, which was filled by the fetch
        # that selected its season
        if self.challenge_type in self.state.season_ids:
            return

        client = self.account.client
        client.set_lang(self.locale)

        await client.get_record_cards()

        # Special handling for game modes that don't have previous parameters

        if self.challenge_type is ChallengeType.IMG_THEATER:
            await self._fetch_img_theater_raw_data(client)
            return

        if self.challenge_type is ChallengeType.HARD_CHALLENGE:
            await self._fetch_hard_challenge_raw_data(client)
            return

        if self.challenge_type is ChallengeType.ANOMALY:
            await self._fetch_anomaly_arbitration_raw_data(client)
            return

        if self.challenge_type is ChallengeType.LABYRINTH:
            raw = await client.get_labyrinth_summary(self.account.uid, raw=True)
            await self._validate_and_save_challenge_data(raw, previous=False, lang=client.lang)
            return

        for previous in (False, True):
            raw = await self._fetch_challenge_raw_data(client, previous=previous)
            if raw is None:
                continue
            await self._validate_and_save_challenge_data(raw, previous=previous, lang=client.lang)

    async def _validate_and_save_challenge_data(
        self, raw: Mapping[str, Any], *, previous: bool, lang: str
    ) -> None:
        try:
            challenge = ChallengeHistory.load_data(raw, challenge_type=self.challenge_type)
        except Exception as e:
            logger.warning(f"Failed to load challenge data for {self.challenge_type!r}: {e}")
            return

        if (
            self.challenge_type in {ChallengeType.SPIRAL_ABYSS, ChallengeType.IMG_THEATER}
            and not self.characters
        ):
            # Only fetch characters when challenge has data
            try:
                self.check_challenge_data(challenge)
            except NoChallengeDataError:
                pass
            else:
                client = self.account.client
                self._raw_characters = await client.get_genshin_characters(
                    self.account.uid, raw=True
                )
                self.characters = [
                    genshin.models.Character(**chara) for chara in self._raw_characters["list"]
                ]

        # Checked before the season ID, since a season without data may have no start time
        try:
            self.check_challenge_data(challenge)
        except NoChallengeDataError:
            return

        try:
            season_id = self._get_season_id(challenge, previous=previous)
        except IndexError:
            # No previous season
            return

        # Save data to db
        await ChallengeHistory.add_data(
            uid=self.account.uid,
            challenge_type=self.challenge_type,
            season_id=season_id,
            raw=raw,
            lang=lang,
        )

    async def _fetch_challenge_raw_data(
        self, client: genshin.Client, *, previous: bool
    ) -> Mapping[str, Any] | None:
        if self.challenge_type is ChallengeType.SPIRAL_ABYSS:
            return await client.get_genshin_spiral_abyss(
                self.account.uid, previous=previous, raw=True
            )

        if self.challenge_type is ChallengeType.MOC:
            return await client.get_starrail_challenge(
                self.account.uid, previous=previous, raw=True
            )

        if self.challenge_type is ChallengeType.PURE_FICTION:
            return await client.get_starrail_pure_fiction(
                self.account.uid, previous=previous, raw=True
            )

        if self.challenge_type is ChallengeType.APC_SHADOW:
            return await client.get_starrail_apc_shadow(
                self.account.uid, previous=previous, raw=True
            )

        if self.challenge_type is ChallengeType.SHIYU_DEFENSE:
            try:
                raw = await client.get_shiyu_defense(self.account.uid, previous=previous, raw=True)
            except ValueError:
                return None

            is_v2 = "pass_fifth_floor" in raw
            challenge = ChallengeHistory.load_data(raw, challenge_type=self.challenge_type)
            if not is_v2:
                challenge = cast("ShiyuDefense", challenge)

                # Backward compatibility, ShiyuDefenseCharacter.mindscape is added in
                # https://github.com/thesadru/genshin.py/commit/4e17d37f84048d2b0a478b45e374f980a7bbe3a3
                is_new_ver = (
                    challenge.floors
                    and challenge.floors[0].node_1.characters
                    and hasattr(challenge.floors[0].node_1.characters[0], "mindscape")
                )

                # No need to fetch agent ranks if the data is using new version
                if challenge.has_data and not self.state.agent_ranks and not is_new_ver:
                    agents = await client.get_zzz_agents(self.account.uid)
                    self.state.agent_ranks = {agent.id: agent.rank for agent in agents}

            return raw

        if self.challenge_type is ChallengeType.ASSAULT:
            return await client.get_deadly_assault(self.account.uid, previous=previous, raw=True)

        if self.challenge_type is ChallengeType.ANNIHILATION:
            return await client.get_annihilation_simulacrum(
                self.account.uid, previous=previous, raw=True
            )

        msg = f"Data fetching for {self.challenge_type!r} is not implemented"
        raise NotImplementedError(msg)

    def check_challenge_data(self, challenge: Challenge | None) -> None:
        """Check if the challenge has data and raise an error if it doesn't"""
        exc = NoChallengeDataError(self.challenge_type)
        if challenge is None:
            raise exc
        if isinstance(challenge, SpiralAbyss):
            if not challenge.floors:
                raise exc
        elif isinstance(challenge, HardChallenge):
            if self.hard_challenge_mode == "single" and not challenge.single_player.has_data:
                raise exc
            if self.hard_challenge_mode == "multi" and not challenge.multi_player.has_data:
                raise exc
        elif isinstance(challenge, AnomalyRecord):
            if not challenge.mini_boss_records:
                raise exc
        elif isinstance(challenge, ShiyuDefenseV2):
            if challenge.brief_info is None:
                raise exc
        elif isinstance(challenge, AnnihilationSimulacrum):
            if not challenge.challenges:
                raise exc
        elif isinstance(challenge, LabyrinthSummary):
            if not challenge.unlocked:
                raise exc
        elif not challenge.has_data:
            raise exc

    def get_season(self, challenge: Challenge) -> StarRailChallengeSeason:
        if isinstance(
            challenge,
            SpiralAbyss
            | ImgTheaterData
            | ShiyuDefense
            | ShiyuDefenseV2
            | DeadlyAssault
            | AnnihilationSimulacrum
            | LabyrinthSummary
            | HardChallenge
            | AnomalyRecord,
        ):
            msg = f"Can't get season for {self.challenge_type}"
            raise TypeError(msg)

        result = next((season for season in challenge.seasons if season.id == self.season_id), None)
        if result is None:
            msg = f"Can't find season with ID {self.season_id}"
            raise ValueError(msg)
        return result

    async def draw_card(
        self,
        session: aiohttp.ClientSession,
        executor: concurrent.futures.Executor,
        loop: asyncio.AbstractEventLoop,
    ) -> File:
        assert self.challenge is not None
        locale = draw_locale(HOYO_LANG_TO_LOCALE[self.challenge.lang], self.account)
        draw_input = DrawInput(
            dark_mode=self.state.dark_mode,
            locale=locale,
            session=session,
            filename="challenge.webp",
            executor=executor,
            loop=loop,
        )

        uid = self.uid if self.account.show_uid else None

        if isinstance(self.challenge, SpiralAbyss):
            return await draw_funcs.draw_spiral_abyss_card(
                draw_input, self.challenge, self.characters, uid
            )
        if isinstance(self.challenge, StarRailChallenge):
            return await draw_funcs.draw_moc_card(
                draw_input, self.challenge, self.get_season(self.challenge), uid
            )
        if isinstance(self.challenge, StarRailPureFiction):
            return await draw_funcs.draw_pure_fiction_card(
                draw_input, self.challenge, self.get_season(self.challenge), uid
            )
        if isinstance(self.challenge, StarRailAPCShadow):
            return await draw_funcs.draw_apc_shadow_card(
                draw_input, self.challenge, self.get_season(self.challenge), uid
            )
        if isinstance(self.challenge, ImgTheaterData):
            traveler = next((c for c in self.characters if c.id in TRAVELER_IDS), None)
            return await draw_funcs.draw_img_theater_card(
                draw_input,
                self.challenge,
                {chara.id: chara.constellation for chara in self.characters},
                traveler.element if traveler is not None else None,
                uid,
            )
        if isinstance(self.challenge, DeadlyAssault):
            return await draw_funcs.draw_assault_card(draw_input, self.challenge, uid)
        if isinstance(self.challenge, AnnihilationSimulacrum):
            return await draw_funcs.draw_annihilation_card(draw_input, self.challenge, uid)
        if isinstance(self.challenge, LabyrinthSummary):
            return await draw_funcs.draw_labyrinth_card(draw_input, self.challenge, uid)
        if isinstance(self.challenge, HardChallenge):
            async with hakushin.HakushinAPI(
                hakushin.Game.GI, lang=locale_to_hakushin_lang(locale)
            ) as api:
                stygian_detail = await api.fetch_stygian_detail(self.challenge.season.id)

            return await draw_funcs.draw_hard_challenge(
                draw_input,
                self.challenge,
                str(self.uid) if self.account.show_uid else blur_uid(self.uid),
                mode=self.hard_challenge_mode,
                stygian_detail=stygian_detail,
            )
        if isinstance(self.challenge, ShiyuDefense):
            return await draw_funcs.draw_shiyu_card(
                draw_input, self.challenge, self.state.agent_ranks, uid
            )
        if isinstance(self.challenge, ShiyuDefenseV2):
            return await draw_funcs.draw_shiyu_v2_card(draw_input, self.challenge, uid)

        if isinstance(self.challenge, AnomalyRecord):  # pyright: ignore[reportUnnecessaryIsInstance]
            return await draw_funcs.draw_anomaly_card(draw_input, self.challenge, uid)

        msg = f"Drawing for {self.challenge_type!r} is not implemented"
        raise NotImplementedError(msg)

    def _add_items(self) -> None:
        self._rows = [
            [ChallengeTypeSelect(GAME_CHALLENGE_TYPES[self.account.game], self.challenge_type)],
            [PhaseSelect()],
        ]

        if self.state.has_mode_buttons:
            self._rows.append([HardChallengeModeSingle(), HardChallengeModeMulti()])

        buttons: list[Button | Select] = [ViewBuffs(), ShowUID(self.account.show_uid)]
        if self.account.game is Game.ZZZ:
            buttons.append(ViewCollection())
        self._rows.append(buttons)

    @property
    def card_embed(self) -> DefaultEmbed:
        embed = DefaultEmbed(self.locale).add_acc_info(self.account)
        return embed.set_image(url="attachment://challenge.webp")

    def render(self, embed: discord.Embed) -> None:
        self.clear_items()
        self.add_item(ui.EmbedContainer(embed, *starmap(ui.ActionRow, self._rows)))
        if self.state.dyk:
            self.add_item(ui.TextDisplay(self.state.dyk))

    async def update(
        self, item: Select[ChallengeView] | Button[ChallengeView], i: Interaction
    ) -> None:
        try:
            self.check_challenge_data(self.challenge)
            file_ = await self.draw_card(i.client.session, i.client.executor, i.client.loop)
        except NoChallengeDataError as e:
            self.state.error_type = self.challenge_type
            embed, _ = get_error_embed(e, self.locale)
            self.render(embed)
            await item.unset_loading_state(i, attachments=[])
            return

        self.state.error_type = None
        self.render(self.card_embed)
        await item.unset_loading_state(i, attachments=[file_])

    async def _load_histories(self, challenge_type: ChallengeType) -> list[ChallengeHistory]:
        histories = await ChallengeHistory.filter(
            uid=self.account.uid, challenge_type=challenge_type
        ).all()
        for history in histories:
            self.challenge_cache[challenge_type][history.season_id] = history.parsed_data
        return histories

    async def fetch_data_and_update_ui(self, i: Interaction) -> None:
        # No data for the current phase, but previous phases may still be
        # available in ChallengeHistory
        with contextlib.suppress(NoChallengeDataError):
            await self._fetch_data()
        await self.save_data(i, {"characters": self._raw_characters})

        histories = await self._load_histories(self.challenge_type)
        if not histories:
            raise NoChallengeDataError(self.challenge_type)

        self.state.phase_type = self.challenge_type
        if self.challenge_type not in self.state.season_ids:
            self.season_id = histories[0].season_id

        phase_select: PhaseSelect = self.get_item("challenge_view.phase_select")
        phase_select.set_options(histories)
        phase_select.translate(self.locale)
        phase_select.update_options_defaults(values=[str(self.season_id)])

        buff_button: ViewBuffs = self.get_item("challenge_view.view_buffs")
        self.item_states[cast("str", buff_button.custom_id)] = (
            buff_button.disabled
        ) = not isinstance(self.challenge, ChallengeWithBuff)

        if self.account.game is Game.ZZZ:
            collection_button: ViewCollection = self.get_item("challenge_view.view_collection")
            self.item_states[cast("str", collection_button.custom_id)] = (
                collection_button.disabled
            ) = not isinstance(self.challenge, LabyrinthSummary)

        show_uid_button: ShowUID = self.get_item("challenge_view.show_uid")
        self.item_states[cast("str", show_uid_button.custom_id)] = show_uid_button.disabled = (
            not isinstance(self.challenge, ShowUIDChallenge)
            or self.author is None
            or self.account.user_id != self.author.id
        )

    async def start(self, i: Interaction) -> None:
        self._add_items()
        self.render(self.card_embed)

        await self.fetch_data_and_update_ui(i)
        self.check_challenge_data(self.challenge)
        file_ = await self.draw_card(i.client.session, i.client.executor, i.client.loop)

        self.state.dyk = await get_dyk(i)
        self.render(self.card_embed)
        await self.save(i)
        self.message = await i.edit_original_response(attachments=[file_], view=self)


class PhaseSelect(PaginatorSelect[ChallengeView]):
    def __init__(self) -> None:
        super().__init__(
            placeholder=LocaleStr(key="abyss.phase_select.placeholder"),
            options=[SelectOption(label="initialized", value="0")],
            custom_id="challenge_view.phase_select",
        )

    def set_options(self, histories: Sequence[ChallengeHistory]) -> None:
        options: list[SelectOption] = []
        for history in histories:
            if history.name is not None:
                options.append(
                    SelectOption(
                        label=history.name,
                        description=history.duration_str,
                        value=str(history.season_id),
                    )
                )
            else:
                options.append(
                    SelectOption(label=history.duration_str, value=str(history.season_id))
                )

        self.options_before_split = options
        self.page_index = 0
        self.options = self.process_options()

    async def callback(self, i: Interaction) -> None:
        changed = self.update_page()
        if changed:
            await i.response.edit_message(view=self.view)
            return

        self.view.season_id = int(self.values[0])
        await self.set_loading_state(i)
        await self.view.update(self, i)


class ChallengeTypeSelect(Select[ChallengeView]):
    def __init__(self, types: Sequence[ChallengeType], selected: ChallengeType) -> None:
        super().__init__(
            placeholder=LocaleStr(key="challenge_type_select.placeholder"),
            options=[
                SelectOption(label=EnumStr(type_), value=type_.value, default=type_ == selected)
                for type_ in types
            ],
            custom_id="challenge_view.type_select",
        )

    async def callback(self, i: Interaction) -> None:
        self.view.challenge_type = ChallengeType(self.values[0])
        await self.set_loading_state(i)
        await self.view.fetch_data_and_update_ui(i)
        await self.view.update(self, i)


class ViewBuffs(Button[ChallengeView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="challenge_view.view_buffs"),
            style=discord.ButtonStyle.blurple,
            disabled=True,
            custom_id="challenge_view.view_buffs",
            row=4,
        )

    async def callback(self, i: Interaction) -> Any:
        challenge = self.view.challenge
        # Switching to a challenge type without data leaves the button in its previous state
        if not isinstance(challenge, ChallengeWithBuff):
            self.disabled = True
            return await i.response.edit_message(view=self.view)

        try:
            season = self.view.get_season(challenge)
        except TypeError:
            season = None

        state = BuffState(
            author_id=i.user.id,
            uid=self.view.uid,
            challenge_type=self.view.challenge_type,
            season_id=self.view.season_id,
        )
        view = BuffView(challenge, season, state, author=i.user, locale=self.view.locale)
        if not view.buffs:
            self.disabled = True
            return await i.response.edit_message(view=self.view)

        first_buff = next(iter(view.buffs.values()), None)
        if first_buff is None:
            self.disabled = True
            return await i.response.edit_message(view=self.view)

        embed = view.get_buff_embed(first_buff, ", ".join(view._buff_usage[first_buff.name]))
        await view.save(i)
        await i.response.send_message(embed=embed, view=view, ephemeral=True)
        view.message = await i.original_response()
        return None


class ShowUID(ToggleButton[ChallengeView]):
    def __init__(self, current: bool) -> None:
        super().__init__(
            current, LocaleStr(key="show_uid"), row=4, custom_id="challenge_view.show_uid"
        )

    async def callback(self, i: Interaction) -> None:
        await super().callback(i, edit=False)
        self.view.account.show_uid = self.current_toggle

        settings = await Settings.get(user_id=i.user.id)
        settings.show_uid = self.current_toggle
        await settings.save(update_fields=("show_uid",))
        await self.set_loading_state(i)
        await self.view.update(self, i)


class HardChallengeModeSingle(Button[ChallengeView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="hard_challenge_type_1", mi18n_game=Game.GENSHIN),
            custom_id="hard_challenge_mode_single",
            style=discord.ButtonStyle.blurple,
        )

    async def callback(self, i: Interaction) -> Any:
        multi_button: HardChallengeModeMulti = self.view.get_item("hard_challenge_mode_multi")
        multi_button.style = discord.ButtonStyle.gray
        self.style = discord.ButtonStyle.blurple

        self.view.hard_challenge_mode = "single"
        await self.set_loading_state(i)
        await self.view.update(self, i)


class HardChallengeModeMulti(Button[ChallengeView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="hard_challenge_type_2", mi18n_game=Game.GENSHIN),
            custom_id="hard_challenge_mode_multi",
        )

    async def callback(self, i: Interaction) -> Any:
        single_button: HardChallengeModeSingle = self.view.get_item("hard_challenge_mode_single")
        single_button.style = discord.ButtonStyle.gray
        self.style = discord.ButtonStyle.blurple

        self.view.hard_challenge_mode = "multi"
        await self.set_loading_state(i)
        await self.view.update(self, i)


class ViewCollection(Button[ChallengeView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="maze_data_collection", mi18n_game=Game.ZZZ),
            style=discord.ButtonStyle.blurple,
            disabled=True,
            custom_id="challenge_view.view_collection",
            row=4,
        )

    async def callback(self, i: Interaction) -> Any:
        challenge = self.view.challenge
        # Switching to another challenge type leaves the button in its previous state
        if not isinstance(challenge, LabyrinthSummary):
            self.disabled = True
            return await i.response.edit_message(view=self.view)

        state = LabyrinthCollectionState(
            author_id=i.user.id, account_id=self.view.account.id, season_id=self.view.season_id
        )
        view = LabyrinthCollectionView(
            self.view.account, challenge, state, i, author=i.user, locale=self.view.locale
        )
        await view.start(i, followup=True, ephemeral=ephemeral(i))
        return None


class LabyrinthCollectionState(PaginatorState):
    account_id: int
    season_id: int


class LabyrinthCollectionView(LayoutPaginatorView[LabyrinthCollectionState]):
    kind = "labyrinth_collection"
    state_model = LabyrinthCollectionState

    def __init__(
        self,
        account: HoyoAccount,
        challenge: LabyrinthSummary,
        state: LabyrinthCollectionState,
        i: Interaction,
        *,
        author: User | Member,
        locale: Locale,
        sid: str | None = None,
    ) -> None:
        embed = (
            DefaultEmbed(locale)
            .add_acc_info(account)
            .set_image(url="attachment://labyrinth_collection.webp")
        )
        pages = [Page(embed=embed) for _ in range(get_labyrinth_page_count(challenge))]
        super().__init__(
            pages, state, sid=sid, set_loading_state=True, author=author, locale=locale
        )

        self._account = account
        self._challenge = challenge
        self._draw_input = DrawInput(
            dark_mode=False,
            locale=draw_locale(
                HOYO_LANG_TO_LOCALE[cast("ChallengeWithLang", challenge).lang], account
            ),
            session=i.client.session,
            filename="labyrinth_collection.webp",
            executor=i.client.executor,
            loop=i.client.loop,
        )

    @classmethod
    async def restore(
        cls, sid: str, state: LabyrinthCollectionState, i: Interaction
    ) -> LabyrinthCollectionView | None:
        account = await HoyoAccount.get_or_none(id=state.account_id)
        if account is None:
            return None
        history = await ChallengeHistory.get_or_none(
            uid=account.uid, challenge_type=ChallengeType.LABYRINTH, season_id=state.season_id
        )
        if history is None:
            return None
        challenge = history.parsed_data
        if not isinstance(challenge, LabyrinthSummary):
            return None
        await HoyoAccount.load_show_uid(account)

        view = cls(account, challenge, state, i, author=i.user, locale=await get_locale(i), sid=sid)
        # The history may have been updated since with a different number of items
        view.current_page = min(view.current_page, len(view.pages) - 1)
        view.render(view.pages[view.current_page])
        return view

    async def _create_file(self) -> File:
        uid = self._account.uid if self._account.show_uid else None
        return await draw_funcs.draw_labyrinth_collection_card(
            self._draw_input, self._challenge, self.current_page, uid
        )
