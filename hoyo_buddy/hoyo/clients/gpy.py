from __future__ import annotations

import asyncio
import contextlib
import math
import random
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, overload

import enka
import genshin
import orjson
import redis.asyncio as aioredis
from loguru import logger
from tortoise import Tortoise

from hoyo_buddy import models
from hoyo_buddy.bot.error_handler import get_error_embed
from hoyo_buddy.config import CONFIG
from hoyo_buddy.constants import (
    ACCOMPANY_READ_ACTION,
    AMBR_TRAVELER_ID_TO_ENKA_TRAVELER_ID,
    AMBR_UI_URL,
    DMG_BONUS_IDS,
    ELEMENT_TO_BONUS_PROP_ID,
    GENSHIN_OVERSEAS_SERVERS,
    GPY_PATH_TO_EKNA_PATH,
    HB_GAME_TO_GPY_GAME,
    LOCALE_TO_HOYO_LANG,
    MANIKEN_BOY_GACHA_ART,
    MANIKEN_GIRL_GACHA_ART,
    MAX_ACCOMPANY_READ_ROUNDS,
    MIMO_AUTO_FINISH_TASK_TYPES,
    MIMO_VALUABLE_KEYWORDS,
    PLAYER_BOY_GACHA_ART,
    PLAYER_GIRL_GACHA_ART,
    POST_REPLIES,
    YATTA_PROP_TYPE_TO_GPY_TYPE,
    ZZZ_ENKA_AGENT_STAT_TYPE_TO_ZZZ_AGENT_PROPERTY,
    ZZZ_ENKA_ELEMENT_TO_ZZZ_ELEMENT_TYPE,
    ZZZ_ENKA_SKILLTYPE_TO_GPY_SKILLTYPE,
    ZZZ_ENKA_SPECIALTY_TO_GPY_SPECIALTY,
    ZZZ_ENKA_STAT_TO_GPY_ZZZ_PROPERTY,
    ZZZ_RARITY_NUM_TO_RARITY,
    contains_traveler_id,
    convert_fight_prop,
)
from hoyo_buddy.db import JSONFile
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.enums import Game, GenshinElement, Locale, MimoBuyScope
from hoyo_buddy.exceptions import (
    MimoServerNotSelectedError,
    NoCardDataError,
    NoMimoServerAccountError,
)
from hoyo_buddy.hoyo.clients.yatta import YattaAPIClient
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.utils import capture_exception, get_now, sleep
from hoyo_buddy.utils.game import get_ascension_from_level, get_max_level_from_ascension

if TYPE_CHECKING:
    import datetime
    from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence

    import yatta

    from hoyo_buddy.db import HoyoAccount


class MimoClaimTaksResult(NamedTuple):
    finished: list[genshin.models.MimoTask]
    claimed_points: int
    all_claimed: bool


class PlanetMarket(genshin.models.PlanetMarket):
    # Not in genshin.py's model
    weekly_countdown: genshin.models.PlanetMarketCountdown
    """Time until the crops that can be sold change."""


def _create_gpy_cache() -> genshin.cache.BaseCache:
    """Create the genshin.py API cache, using Redis if available."""
    static_ttl = 3600 * 24 * 31  # 31 days
    if CONFIG.redis_url:
        redis = aioredis.from_url(CONFIG.redis_url)
        return genshin.RedisCache(redis, static_ttl=static_ttl)
    return genshin.SQLiteCache(static_ttl=static_ttl)


class ProxyGenshinClient(genshin.Client):
    def __init__(
        self,
        *args,
        region: genshin.Region = genshin.Region.OVERSEAS,
        use_proxy: bool = True,
        proxy_url: str | None = None,
        **kwargs,
    ) -> None:
        effective_proxy: str | None = None
        if region is genshin.Region.OVERSEAS and use_proxy:
            effective_proxy = proxy_url if proxy_url is not None else CONFIG.proxy
        logger.debug(
            f"ProxyGenshinClient initialized with proxy: {effective_proxy!r} (region={region})"
        )
        super().__init__(
            *args,
            debug=True,
            cache=_create_gpy_cache(),
            region=region,
            proxy=effective_proxy,
            **kwargs,
        )
        self._use_proxy = use_proxy
        self._proxy_url = proxy_url

    @property
    def use_proxy(self) -> bool:
        return self._use_proxy

    @use_proxy.setter
    def use_proxy(self, value: bool) -> None:
        effective_proxy = self._proxy_url if self._proxy_url is not None else CONFIG.proxy
        if effective_proxy is None:
            logger.warning("Proxy is not set in the config, setting use_proxy will have no effect.")

        if value and self.region is genshin.Region.OVERSEAS:
            self.proxy = effective_proxy
        else:
            self.proxy = None
        self._use_proxy = value


class GenshinClient(ProxyGenshinClient):
    def __init__(self, account: HoyoAccount) -> None:
        game = HB_GAME_TO_GPY_GAME[account.game]

        super().__init__(
            account.cookies,
            game=game,
            uid=account.uid,
            region=account.region,
            device_id=account.device_id,
            device_fp=account.device_fp,
            use_proxy=False,
        )
        self._account = account
        self.on_cookie_update = self._save_cookies

    async def _save_cookies(self, cookies: Mapping[str, str]) -> None:
        self._account.cookies = "; ".join(f"{k}={v}" for k, v in cookies.items())
        vars(self._account).pop("dict_cookies", None)
        await self._account.save(update_fields=("cookies",))

    async def get_planet_market(
        self, uid: int | None = None, *, lang: str | None = None
    ) -> PlanetMarket:
        return PlanetMarket(**await self._request_planet_market("shop/home", uid, lang=lang))

    async def _request_mimo(
        self,
        endpoint: str,
        *,
        method: str | None = None,
        params: Mapping[str, Any] | None = None,
        data: Any = None,
    ) -> Any:
        try:
            return await super()._request_mimo(endpoint, method=method, params=params, data=data)
        except genshin.GenshinException as e:
            # Genshin returns -510001 when no game account is bound for the current season.
            # Binding requests the index endpoint itself, so skip it to avoid infinite recursion
            if (
                e.retcode != -510001
                or self._account.game is not Game.GENSHIN
                or endpoint == "index"
            ):
                raise

        await self._ensure_mimo_account_bound()
        return await super()._request_mimo(endpoint, method=method, params=params, data=data)

    async def _get_genshin_mimo_game(self) -> genshin.models.MimoGame | None:
        games = await self.get_mimo_games()
        return next((game for game in games if game.game is genshin.Game.GENSHIN), None)

    async def _get_mimo_account_to_bind(self) -> genshin.models.GenshinAccount:
        server = self._account.mimo_server
        if server is not None:
            account = await self.get_server_account(server)
            if account is None:
                raise NoMimoServerAccountError(server)
            return account

        accounts = [await self.get_server_account(server) for server in GENSHIN_OVERSEAS_SERVERS]
        accounts = [account for account in accounts if account is not None]
        if len(accounts) != 1:
            raise MimoServerNotSelectedError
        return accounts[0]

    async def _ensure_mimo_account_bound(self) -> None:
        mimo_game = await self._get_genshin_mimo_game()
        if mimo_game is None or mimo_game.bound_uid is not None:
            return

        account = await self._get_mimo_account_to_bind()
        try:
            await self.bind_mimo_account(account.uid, version_id=mimo_game.version_id)
        except genshin.GenshinException:
            # The mimo auto tasks run at the same time, another one may have just bound the account
            mimo_game = await self._get_genshin_mimo_game()
            if mimo_game is None or mimo_game.bound_uid is None:
                raise

    def set_lang(self, locale: Locale) -> None:
        if self._account.game is Game.STARRAIL and locale is Locale.turkish:
            self.lang = "en-us"
            return

        self.lang = (
            "zh-cn"
            if self.region is genshin.Region.CHINESE
            else LOCALE_TO_HOYO_LANG.get(locale, "en-us")
        )

    def get_daily_reward_embed(
        self, daily_reward: genshin.models.DailyReward, locale: Locale, *, blur: bool
    ) -> DefaultEmbed:
        return (
            DefaultEmbed(
                locale,
                title=LocaleStr(key="reward_claimed_title"),
                description=f"{daily_reward.name} x{daily_reward.amount}",
            )
            .set_thumbnail(url=daily_reward.icon)
            .add_acc_info(self._account, blur=blur)
            .set_footer(text=LocaleStr(key="checkin_reward_embed_footer"))
        )

    def get_accompany_embed(
        self,
        result: genshin.models.AccompanyResult | None,
        character_name: str,
        locale: Locale,
        *,
        read_points: int | None = None,
    ) -> DefaultEmbed:
        accompany_desc = (
            LocaleStr(
                key="accompany_success_desc",
                days=result.accompany_days,
                points=result.points_increased,
            )
            if result is not None
            else None
        )
        read_desc = (
            LocaleStr(key="accompany_read_success_desc", points=read_points)
            if read_points is not None
            else None
        )
        if accompany_desc is not None and read_desc is not None:
            description = LocaleStr(
                custom_str="{accompany}\n{read}", accompany=accompany_desc, read=read_desc
            )
        else:
            description = accompany_desc or read_desc

        title_key = "accompany_success_title" if result is not None else "accompany_read_title"
        return DefaultEmbed(
            locale,
            title=LocaleStr(key=title_key, character=character_name),
            description=description,
        ).add_acc_info(self._account, blur=False)

    @staticmethod
    def get_accompany_read_action(
        details: genshin.models.AccompanyCharacterDetails,
    ) -> genshin.models.AccompanyAction | None:
        if details.award_info is None:
            return None
        return next(
            (a for a in details.award_info.actions if a.action == ACCOMPANY_READ_ACTION), None
        )

    async def _iter_accompany_post_ids(self, topic_id: int) -> AsyncGenerator[int]:
        page: genshin.models.AccompanyPostList | None = None
        while page is None or not page.is_last:
            page = await self.get_accompany_character_posts(
                topic_id=topic_id, tab="discussions", sort="new", previous=page
            )
            if not page.posts:
                return
            for post in page.posts:
                yield post.id

    async def _browse_accompany_posts(
        self, post_ids: AsyncIterator[int], *, topic_id: int, count: int
    ) -> int:
        browsed = 0
        async for post_id in post_ids:
            if browsed > 0:
                await sleep("accompany_read")
            await self.browse_accompany_character_post(post_id=post_id, topic_id=topic_id)
            browsed += 1
            if browsed >= count:
                break
        return browsed

    async def read_accompany_posts(self, details: genshin.models.AccompanyCharacterDetails) -> int:
        """Read the fewest posts needed to complete a character's daily reading task.

        Returns:
            The accompany points gained from reading.
        """
        topic_id = details.info.topic_id
        start_points = details.accompany_info.points
        gained = 0

        async with contextlib.aclosing(self._iter_accompany_post_ids(topic_id)) as post_ids:
            for _ in range(MAX_ACCOMPANY_READ_ROUNDS):
                action = self.get_accompany_read_action(details)
                if action is None or action.done or action.points <= 0:
                    break

                # The API doesn't expose how many posts were read today, so assume none were;
                # posts that were already counted are made up for in the next round
                count = max(1, math.ceil((action.max_points_per_day - gained) / action.points))
                browsed = await self._browse_accompany_posts(
                    post_ids, topic_id=topic_id, count=count
                )
                if browsed == 0:
                    break

                await sleep("accompany_read_sync")
                details = await self.get_accompany_character_details(topic_id=topic_id)
                previous_gained = gained
                gained = details.accompany_info.points - start_points
                # Stop if reading made no progress, the server isn't counting reads
                if browsed < count or gained <= previous_gained:
                    break

        return gained

    @staticmethod
    def _convert_character_id_to_enka_format(character_id: str) -> str:
        """Convert character ID to the format used by EnkaAPI."""
        return (
            AMBR_TRAVELER_ID_TO_ENKA_TRAVELER_ID[character_id]
            if contains_traveler_id(character_id)
            else character_id
        )

    async def update_pc_icons(self) -> dict[str, str]:
        fields = await self.get_lineup_fields(use_cache=False)
        pc_icons = {str(character.id): character.pc_icon for character in fields.characters}
        await JSONFile.write("pc_icons.json", pc_icons)
        return pc_icons

    @staticmethod
    async def convert_gi_character(
        character: genshin.models.GenshinDetailCharacter,
    ) -> models.HoyolabGICharacter:
        """Convert GenshinDetailCharacter from gpy to HoyolabGICharacter that's used for drawing cards."""
        weapon = models.HoyolabGIWeapon(
            name=character.weapon.name,
            icon=character.weapon.icon,
            refinement=character.weapon.refinement,
            level=character.weapon.level,
            max_level=get_max_level_from_ascension(character.weapon.ascension, Game.GENSHIN),
            rarity=character.weapon.rarity,
            stats=[
                models.HoyolabGIStat(
                    type=convert_fight_prop(character.weapon.main_stat.info.type),
                    formatted_value=character.weapon.main_stat.final,
                )
            ],
        )
        if character.weapon.sub_stat is not None:
            weapon.stats.append(
                models.HoyolabGIStat(
                    type=convert_fight_prop(character.weapon.sub_stat.info.type),
                    formatted_value=character.weapon.sub_stat.final,
                )
            )

        constellations = [
            models.HoyolabGIConst(icon=const.icon, unlocked=const.activated)
            for const in character.constellations
        ]

        artifacts = [
            models.HoyolabGIArtifact(
                icon=artifact.icon,
                rarity=artifact.rarity,
                level=artifact.level,
                main_stat=models.HoyolabGIStat(
                    type=convert_fight_prop(artifact.main_stat.info.type),
                    formatted_value=artifact.main_stat.value,
                ),
                sub_stats=[
                    models.HoyolabGIStat(
                        type=convert_fight_prop(sub_stat.info.type),
                        formatted_value=sub_stat.value,
                        rolls=sub_stat.times + 1,
                    )
                    for sub_stat in artifact.sub_stats
                ],
                pos=artifact.pos,
            )
            for artifact in character.artifacts
        ]

        highest_dmg_bonus_stat = None
        for prop in character.selected_properties:
            if prop.info.type in DMG_BONUS_IDS:
                highest_dmg_bonus_stat = models.HoyolabGIStat(
                    type=convert_fight_prop(prop.info.type), formatted_value=prop.final
                )
            break
        if highest_dmg_bonus_stat is None:
            prop_id = ELEMENT_TO_BONUS_PROP_ID[GenshinElement(character.element)]
            prop = next(
                (prop for prop in character.element_properties if prop.info.type == prop_id), None
            )
            if prop is None:
                msg = f"Couldn't find the highest damage bonus stat for {character.name} ({character.element})"
                raise ValueError(msg)

            highest_dmg_bonus_stat = models.HoyolabGIStat(
                type=convert_fight_prop(prop_id), formatted_value=prop.final
            )

        costume: models.HoyolabGICostume | None = None
        async with enka.GenshinClient() as client:
            if character.costumes:
                costumes: dict[str, dict[str, Any]] | None = client._assets.character_data[
                    str(character.id)
                ].get("Costumes")
                if costumes:
                    char_costume = character.costumes[0]
                    costume_data = costumes.get(str(char_costume.id))
                    if costume_data:
                        ui_path = costume_data["Art"].removeprefix("/ui/").removesuffix(".png")
                        costume = models.HoyolabGICostume(
                            id=char_costume.id,
                            icon=models.HoyolabGICharacterIcon(
                                gacha=AMBR_UI_URL.format(filename=ui_path)
                            ),
                        )

            if "10000117" in str(character.id):
                key = "10000117-11702"
            elif "10000118" in str(character.id):
                key = "10000118-11802"
            else:
                key = str(character.id)

            talent_order = client._assets.character_data[key]["SkillOrder"]

        if "10000005" in str(character.id):  # PlayerBoy
            gacha_art = PLAYER_BOY_GACHA_ART
        elif "10000007" in str(character.id):  # PlayerGirl
            gacha_art = PLAYER_GIRL_GACHA_ART
        elif "10000117" in str(character.id):  # Maniken Boy
            gacha_art = MANIKEN_BOY_GACHA_ART
        elif "10000118" in str(character.id):  # Maniken Girl
            gacha_art = MANIKEN_GIRL_GACHA_ART
        else:
            gacha_art = character.gacha_art

        icon = models.HoyolabGICharacterIcon(gacha=gacha_art)

        return models.HoyolabGICharacter(
            id=character.id,
            name=character.name,
            element=GenshinElement(character.element),
            highest_dmg_bonus_stat=highest_dmg_bonus_stat,
            stats={
                convert_fight_prop(prop.info.type): models.HoyolabGIStat(
                    type=convert_fight_prop(prop.info.type), formatted_value=prop.final
                )
                for prop in character.selected_properties
            },
            rarity=character.rarity,
            weapon=weapon,
            constellations=constellations,
            talent_order=talent_order,
            talents=[
                models.HoyolabGITalent(icon=talent.icon, level=talent.level, id=talent.id)
                for talent in character.skills
            ],
            artifacts=artifacts,
            friendship_level=character.friendship,
            level=character.level,
            max_level=get_max_level_from_ascension(
                get_ascension_from_level(character.level, ascended=True, game=Game.GENSHIN),
                Game.GENSHIN,
            ),
            icon=icon,
            costume=costume,
        )

    @staticmethod
    def get_lc_stats(
        lc: models.LightCone, detail: yatta.LightConeDetail, manual_avatar: dict[str, Any]
    ) -> list[models.Stat]:
        lc_stats: list[models.Stat] = []
        stat_values = YattaAPIClient.calculate_lc_stat_values(detail, lc.level)

        for stat_id, value in stat_values.items():
            converted_stat_id = YattaAPIClient.convert_upgrade_stat_key(stat_id)

            if converted_stat_id not in YATTA_PROP_TYPE_TO_GPY_TYPE:
                logger.error(
                    f"Unknown stat ID {converted_stat_id} for Light Cone {lc.name} ({lc.id})"
                )
                continue

            if converted_stat_id not in manual_avatar:
                logger.error(
                    f"Stat ID {converted_stat_id} not found in manual avatar for Light Cone {lc.name} ({lc.id})"
                )
                continue

            lc_stats.append(
                models.Stat(
                    type=YATTA_PROP_TYPE_TO_GPY_TYPE[converted_stat_id],
                    icon=manual_avatar[converted_stat_id].get("icon", ""),
                    formatted_value=str(int(value)),
                )
            )

        return lc_stats

    @staticmethod
    def convert_hsr_character(
        c: genshin.models.StarRailDetailCharacter, manual_avatar: dict[str, Any]
    ) -> models.HoyolabHSRCharacter:
        """Convert StarRailDetailCharacter from gpy to HoyolabHSRCharacter that's used for drawing cards."""
        prop_icons: dict[int, str] = {
            YATTA_PROP_TYPE_TO_GPY_TYPE[stat_id]: manual_avatar[stat_id].get("icon", "")
            for stat_id in manual_avatar
            if stat_id in YATTA_PROP_TYPE_TO_GPY_TYPE
        }
        prop_icons = {k: v for k, v in prop_icons.items() if v}  # remove empty icons

        if c.equip is not None:
            light_cone = models.LightCone(
                id=c.equip.id,
                level=c.equip.level,
                superimpose=c.equip.rank,
                name=c.equip.name,
                max_level=get_max_level_from_ascension(
                    get_ascension_from_level(c.equip.level, ascended=True, game=Game.STARRAIL),
                    Game.STARRAIL,
                ),
                rarity=c.equip.rarity,
                stats=[],  # to be filled in later by add_lc_stats
            )
        else:
            light_cone = None

        relics = [
            models.Relic(
                id=relic.id,
                level=relic.level,
                rarity=relic.rarity,
                icon=relic.icon,
                main_stat=models.Stat(
                    type=relic.main_property.property_type,
                    icon=prop_icons[relic.main_property.property_type],
                    formatted_value=relic.main_property.value,
                ),
                sub_stats=[
                    models.Stat(
                        type=sub_property.property_type,
                        icon=prop_icons[sub_property.property_type],
                        formatted_value=sub_property.value,
                        rolls=sub_property.times,
                    )
                    for sub_property in relic.properties
                    if sub_property.property_type in prop_icons
                ],
                type=enka.hsr.RelicType(relic.pos),
            )
            for relic in list(c.relics) + list(c.ornaments)
        ]
        return models.HoyolabHSRCharacter(
            id=str(c.id),
            element=c.element,
            name=c.name,
            level=c.level,
            eidolons_unlocked=c.rank,
            rarity=c.rarity,
            light_cone=light_cone,
            relics=relics,
            stats=[
                models.Stat(
                    type=prop.property_type,
                    icon=prop_icons[prop.property_type],
                    formatted_value=prop.final,
                )
                for prop in c.properties
                if prop.property_type in prop_icons
            ],
            traces=[
                models.Trace(anchor=skill.anchor, icon=skill.item_url, level=skill.level)
                for skill in c.skills
            ],
            eidolons=[
                models.Eidolon(icon=eidolon.icon, unlocked=eidolon.is_unlocked)
                for eidolon in c.ranks
            ],
            ex_eidolon=next(
                (
                    models.Eidolon(icon=rank.icon, unlocked=True)
                    for rank in c.ex_ranks
                    if rank.is_unlocked
                ),
                None,
            ),
            max_level=get_max_level_from_ascension(
                get_ascension_from_level(c.level, ascended=True, game=Game.STARRAIL), Game.STARRAIL
            ),
            path=GPY_PATH_TO_EKNA_PATH[c.path],
            is_wearing_outfit=c.is_wearing_outfit,
        )

    @staticmethod
    def convert_zzz_character(agent: enka.zzz.Agent) -> models.ZZZEnkaCharacter:
        """Convert Agent from enka.zzz to ZZZEnkaCharacter that's used for drawing cards."""
        # enka leaves stats empty when asset data for the agent or its gear is missing
        if not agent.stats:
            raise NoCardDataError(agent.name or str(agent.id), str(agent.id))

        w_engine: models.WEngine | None = None
        if agent.w_engine is not None:
            w_engine = models.WEngine(
                icon=agent.w_engine.icon,
                level=agent.w_engine.level,
                refinement=agent.w_engine.phase,
                name=agent.w_engine.name,
                properties=[
                    models.ZZZStat(
                        name=agent.w_engine.sub_stat.name,
                        type=ZZZ_ENKA_STAT_TO_GPY_ZZZ_PROPERTY[agent.w_engine.sub_stat.type],
                        value=agent.w_engine.sub_stat.formatted_value,
                    )
                ]
                if agent.w_engine.sub_stat is not None  # pyright: ignore[reportUnnecessaryComparison]
                and agent.w_engine.sub_stat.type in ZZZ_ENKA_STAT_TO_GPY_ZZZ_PROPERTY
                else [],
                main_properties=[
                    models.ZZZStat(
                        name=agent.w_engine.main_stat.name,
                        type=ZZZ_ENKA_STAT_TO_GPY_ZZZ_PROPERTY[agent.w_engine.main_stat.type],
                        value=agent.w_engine.main_stat.formatted_value,
                    )
                ]
                if agent.w_engine.main_stat.type in ZZZ_ENKA_STAT_TO_GPY_ZZZ_PROPERTY
                else [],
            )
        props = [
            models.ZZZStat(
                name=stat.name,
                type=ZZZ_ENKA_AGENT_STAT_TYPE_TO_ZZZ_AGENT_PROPERTY[stat_type],
                value=stat.formatted_value,
            )
            for stat_type, stat in agent.stats.items()
            if stat_type in ZZZ_ENKA_AGENT_STAT_TYPE_TO_ZZZ_AGENT_PROPERTY
        ]
        discs = [
            models.ZZZDiscDrive(
                id=disc.id,
                level=disc.level,
                main_properties=[
                    models.ZZZStat(
                        name=disc.main_stat.name,
                        type=ZZZ_ENKA_STAT_TO_GPY_ZZZ_PROPERTY[disc.main_stat.type],
                        value=disc.main_stat.formatted_value,
                    )
                ]
                if disc.main_stat.type in ZZZ_ENKA_STAT_TO_GPY_ZZZ_PROPERTY
                else [],
                properties=[
                    models.ZZZStat(
                        name=prop.name,
                        type=ZZZ_ENKA_STAT_TO_GPY_ZZZ_PROPERTY[prop.type],
                        value=prop.formatted_value,
                    )
                    for prop in disc.sub_stats
                    if prop.type in ZZZ_ENKA_STAT_TO_GPY_ZZZ_PROPERTY
                ],
                rarity=ZZZ_RARITY_NUM_TO_RARITY[disc.rarity_num],
                position=disc.slot,
            )
            for disc in agent.discs
        ]
        skills = [
            models.ZZZSkill(level=skill.level, type=ZZZ_ENKA_SKILLTYPE_TO_GPY_SKILLTYPE[skill.type])
            for skill in agent.skills
        ]
        return models.ZZZEnkaCharacter(
            id=agent.id,
            name=agent.name,
            level=agent.level,
            element=ZZZ_ENKA_ELEMENT_TO_ZZZ_ELEMENT_TYPE.get(agent.elements[0])
            or ZZZ_ENKA_ELEMENT_TO_ZZZ_ELEMENT_TYPE[agent.elements[-1]],
            w_engine=w_engine,
            properties=props,
            discs=discs,
            rank=agent.mindscape,
            skills=skills,
            outfit_id=agent.skin_id,
            specialty=ZZZ_ENKA_SPECIALTY_TO_GPY_SPECIALTY.get(agent.specialty, None),
        )

    async def get_hoyolab_gi_characters(self) -> list[models.HoyolabGICharacter]:
        """Get Genshin Impact detailed characters in HoyolabGI format."""
        data = await self.get_genshin_detailed_characters(self._account.uid, raw=True)
        return await self.parse_hoyolab_gi_characters(data)

    @classmethod
    async def parse_hoyolab_gi_characters(
        cls, data: Mapping[str, Any]
    ) -> list[models.HoyolabGICharacter]:
        """Parse raw `get_genshin_detailed_characters` data in HoyolabGI format."""
        characters = genshin.models.GenshinDetailCharacters(**data).characters
        return [await cls.convert_gi_character(chara) for chara in characters]

    async def get_hoyolab_hsr_characters(self) -> list[models.HoyolabHSRCharacter]:
        """Get characters in HoyolabHSR format."""
        data = await self.get_starrail_characters(self.uid, raw=True)
        return await self.parse_hoyolab_hsr_characters(data)

    @classmethod
    async def parse_hoyolab_hsr_characters(
        cls, data: Mapping[str, Any]
    ) -> list[models.HoyolabHSRCharacter]:
        """Parse raw `get_starrail_characters` data in HoyolabHSR format."""
        response = genshin.models.StarRailDetailCharacterResponse(**data)

        async with YattaAPIClient() as yatta_client:
            manual_avatar = await yatta_client.fetch_manual_avatar()

        return [cls.convert_hsr_character(c, manual_avatar) for c in response.avatar_list]

    async def get_raw_zzz_agent_upgrade_guides(
        self, ids: Sequence[int], uid: int | None = None
    ) -> list[Mapping[str, Any]]:
        """Fetch raw detailed build data for the given agents, batched 10 per request."""
        batches = [ids[i : i + 10] for i in range(0, len(ids), 10)]
        tasks = [self.get_zzz_agent_upgrade_guide(batch, uid=uid, raw=True) for batch in batches]
        return list(await asyncio.gather(*tasks))

    @staticmethod
    def parse_zzz_agent_upgrade_guides(
        data: Sequence[Mapping[str, Any]],
    ) -> dict[int, genshin.models.ZZZAgentUpgradeGuide]:
        """Parse `get_raw_zzz_agent_upgrade_guides` data by agent ID."""
        guides = (
            genshin.models.ZZZAgentUpgradeGuide(**item) for batch in data for item in batch["list"]
        )
        return {guide.avatar.id: guide for guide in guides}

    async def update_cookie_token(self) -> None:
        """Update the cookie token."""
        parsed_cookies = self._account.dict_cookies
        cookies = await genshin.fetch_cookie_with_stoken_v2(parsed_cookies, token_types=[2, 4])
        parsed_cookies.update(cookies)
        self.set_cookies(parsed_cookies)
        new_str_cookies = "; ".join(f"{k}={v}" for k, v in parsed_cookies.items())

        self._account.cookies = new_str_cookies
        await self._account.save(update_fields=("cookies",))

    async def redeem_codes(
        self,
        codes: Sequence[str],
        *,
        locale: Locale,
        blur: bool = True,
        skip_redeemed: bool = True,
        hide_region_locked: bool = False,
    ) -> DefaultEmbed | None:
        """Redeem multiple codes and return an embed with the results."""
        if not codes:
            return None

        results: list[tuple[str, str, bool]] = []
        for code in codes:
            if not code or (
                code.capitalize() in {c.capitalize() for c in self._account.redeemed_codes}
                and skip_redeemed
            ):
                continue

            try:
                msg, success = await self.redeem_code(
                    code.strip(), locale=locale, raise_region_lock=hide_region_locked
                )
            except genshin.errors.RedemptionRegionLock:
                await sleep("redeem")
                continue

            results.append((code, msg, success))
            await sleep("redeem")

        if not results:
            return None
        return self.get_redeem_codes_embed(results, locale=locale, blur=blur)

    def get_redeem_codes_embed(
        self, results: list[tuple[str, str, bool]], *, locale: Locale, blur: bool
    ) -> DefaultEmbed:
        # get the first 25 results
        results = results[:25]
        embed = DefaultEmbed(
            locale, title=LocaleStr(key="redeem_command_embed.title")
        ).add_acc_info(self._account, blur=blur)
        for result in results:
            name = f"{'✅' if result[2] else '❌'} {result[0]}"
            embed.add_field(name=name, value=result[1])

        return embed

    async def _add_to_redeemed_codes(self, code: str) -> None:
        await Tortoise.get_connection("default").execute_query(
            "UPDATE hoyoaccount SET redeemed_codes = CASE WHEN NOT redeemed_codes @> $2::jsonb THEN redeemed_codes || $2::jsonb ELSE redeemed_codes END WHERE id = $1;",
            [self._account.id, orjson.dumps(code).decode()],
        )

    @staticmethod
    def _handle_redeem_error(e: Exception, locale: Locale) -> str:
        embed, _ = get_error_embed(e, locale)

        assert embed.title is not None
        if embed.description is None:
            return embed.title
        if "HoYo API Error" in embed.title:
            return embed.description
        return f"{embed.title}\n{embed.description}"

    async def redeem_code(
        self, code: str, *, locale: Locale, raise_region_lock: bool = False
    ) -> tuple[str, bool]:
        """Redeem a code, return a message and a boolean indicating success.

        Args:
            code: The code to redeem.
            locale: Locale of the returned message.
            raise_region_lock: Re-raise RedemptionRegionLock (after saving the code as redeemed)
                instead of returning its error message.
        """
        success = False

        try:
            if code in self._account.redeemed_codes:
                raise genshin.RedemptionClaimed

            await super().redeem_code(code)
        except genshin.InvalidCookies:
            # genshin.py already tried refreshing the cookie token with stoken
            can_refresh = "stoken" in self._account.dict_cookies and (
                "ltmid_v2" in self._account.dict_cookies
            )
            retcode = 1000 if can_refresh else 999
            msg = self._handle_redeem_error(genshin.GenshinException({"retcode": retcode}), locale)
        except genshin.RedemptionCooldown:
            # sleep then retry
            await sleep("redeem")
            return await self.redeem_code(code, locale=locale, raise_region_lock=raise_region_lock)
        except Exception as e:
            if isinstance(e, genshin.RedemptionException):
                await self._add_to_redeemed_codes(code)
            if raise_region_lock and isinstance(e, genshin.errors.RedemptionRegionLock):
                raise

            msg = self._handle_redeem_error(e, locale)
        else:
            await self._add_to_redeemed_codes(code)
            success = True
            msg = LocaleStr(key="redeem_code.success").translate(locale)

        return msg, success

    async def update_cookies_for_checkin(self) -> dict[str, str] | None:
        """Update client cookies for check-in if the client region is CN."""
        if self.region is genshin.Region.OVERSEAS:
            return None

        cookies = self._account.dict_cookies
        if "stoken" not in cookies or "mid" not in cookies:
            return None

        cookie_token = (await genshin.cn_fetch_cookie_token_with_stoken_v2(cookies))["cookie_token"]
        cookies["cookie_token"] = cookie_token
        cookies["account_id"] = cookies["ltuid"]
        self.set_cookies(cookies)
        return cookies

    async def request_daily_reward(
        self,
        endpoint: str,
        *,
        game: genshin.Game | None = None,
        method: str = "GET",
        lang: str | None = None,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        challenge: Mapping[str, str] | None = None,
        **kwargs,
    ) -> Mapping[str, str]:
        """Claim the daily reward."""
        await self.update_cookies_for_checkin()
        return await super().request_daily_reward(
            endpoint,
            game=game,
            method=method,
            lang=lang,
            params=params,
            headers=headers,
            challenge=challenge,
            **kwargs,
        )

    @overload
    async def get_notes_(self, game: Literal[genshin.Game.GENSHIN]) -> genshin.models.Notes: ...

    @overload
    async def get_notes_(
        self, game: Literal[genshin.Game.STARRAIL]
    ) -> genshin.models.StarRailNote: ...

    @overload
    async def get_notes_(self, game: Literal[genshin.Game.ZZZ]) -> genshin.models.ZZZNotes: ...

    @overload
    async def get_notes_(
        self, game: Literal[genshin.Game.HONKAI]
    ) -> genshin.models.HonkaiNotes: ...

    async def get_notes_(
        self,
        game: Literal[
            genshin.Game.GENSHIN, genshin.Game.STARRAIL, genshin.Game.ZZZ, genshin.Game.HONKAI
        ],
    ) -> (
        genshin.models.Notes
        | genshin.models.StarRailNote
        | genshin.models.ZZZNotes
        | genshin.models.HonkaiNotes
    ):
        uid = self._account.uid

        if game is genshin.Game.GENSHIN:
            return await super().get_genshin_notes(uid)
        if game is genshin.Game.STARRAIL:
            return await super().get_starrail_notes(uid)
        if game is genshin.Game.ZZZ:
            return await super().get_zzz_notes(uid)
        if game is genshin.Game.HONKAI:
            return await super().get_honkai_notes(uid)

    async def get_genshin_notes(self) -> genshin.models.Notes:
        return await self.get_notes_(genshin.Game.GENSHIN)

    async def get_starrail_notes(self) -> genshin.models.StarRailNote:
        return await self.get_notes_(genshin.Game.STARRAIL)

    async def get_zzz_notes(self) -> genshin.models.ZZZNotes:
        return await self.get_notes_(genshin.Game.ZZZ)

    async def get_honkai_notes(self) -> genshin.models.HonkaiNotes:
        return await self.get_notes_(genshin.Game.HONKAI)

    async def get_raw_notes(self) -> Mapping[str, Any]:
        """Get the account's real-time notes as the API returns them."""
        uid, game = self._account.uid, self._account.game
        if game is Game.GENSHIN:
            return await super().get_genshin_notes(uid, raw=True)
        if game is Game.STARRAIL:
            return await super().get_starrail_notes(uid, raw=True)
        if game is Game.ZZZ:
            return await super().get_zzz_notes(uid, raw=True)
        if game is Game.HONKAI:
            return await super().get_honkai_notes(uid, raw=True)

        msg = f"{game} has no real-time notes"
        raise ValueError(msg)

    async def get_mimo_tasks(
        self, *, game_id: int, version_id: int
    ) -> Sequence[genshin.models.MimoTask]:
        return await super().get_mimo_tasks(game_id=game_id, version_id=version_id)

    async def finish_and_claim_mimo_tasks(
        self, *, game_id: int, version_id: int
    ) -> MimoClaimTaksResult:
        finished_tasks: list[genshin.models.MimoTask] = []
        finished = False  # True if at least one task was finished
        claimed_points = 0

        tasks = await self.get_mimo_tasks(game_id=game_id, version_id=version_id)

        for task in tasks:
            if task.status is not genshin.models.MimoTaskStatus.ONGOING:
                continue

            if task.type in MIMO_AUTO_FINISH_TASK_TYPES:
                try:
                    await self.finish_mimo_task(task.id, game_id=game_id, version_id=version_id)
                    await sleep("mimo_task")
                except genshin.GenshinException as e:
                    if e.retcode == -500001:  # Invalid fields in calculation
                        continue
                    raise
                finished = True

            elif task.type is genshin.models.MimoTaskType.COMMENT:
                url_data = orjson.loads(task.jump_url)
                args: dict[str, str] | None = url_data.get("args")
                if args is None:
                    continue

                post_id: str | None = args.get("post_id")
                if post_id is not None:
                    try:
                        reply_id = await self.reply_to_post(
                            random.choice(POST_REPLIES), post_id=int(post_id)
                        )
                    except genshin.AccountMuted:
                        await sleep("mimo_comment")
                    else:
                        await sleep("mimo_comment")
                        await self.delete_reply(reply_id=reply_id, post_id=int(post_id))
                        await sleep("mimo_comment")
                    finished = True

                topic_id: str | None = args.get("topic_id")
                if topic_id is not None:
                    await self.join_topic(int(topic_id))
                    await sleep("mimo_comment")
                    await self.leave_topic(int(topic_id))
                    await sleep("mimo_comment")
                    finished = True

        if finished:
            tasks = await self.get_mimo_tasks(game_id=game_id, version_id=version_id)

        for task in tasks:
            if task.status is genshin.models.MimoTaskStatus.FINISHED:
                try:
                    await self.claim_mimo_task_reward(
                        task.id, game_id=game_id, version_id=version_id
                    )
                    await sleep("mimo_task")
                except genshin.GenshinException as e:
                    if e.retcode == -500001:  # Invalid fields in calculation
                        continue
                    raise

                finished_tasks.append(task)
                claimed_points += task.point

        return MimoClaimTaksResult(
            finished_tasks,
            claimed_points,
            all(task.status is genshin.models.MimoTaskStatus.CLAIMED for task in tasks),
        )

    async def get_mimo_valuables(
        self, *, game_id: int, version_id: int, scope: MimoBuyScope = MimoBuyScope.ALL
    ) -> list[genshin.models.MimoShopItem]:
        """Get the shop's currency items with English names, from most to least expensive."""
        original_lang = self.lang
        self.lang = "en-us"
        try:
            items = await self.get_mimo_shop_items(game_id=game_id, version_id=version_id)
        finally:
            self.lang = original_lang

        valuables = [
            item for item in items if any(kw in item.name for kw in MIMO_VALUABLE_KEYWORDS)
        ]
        valuables.sort(key=lambda item: item.cost, reverse=True)
        # Picked regardless of stock: once the top item is bought out, nothing cheaper replaces it
        if scope is MimoBuyScope.MOST_EXPENSIVE:
            return valuables[:1]
        return valuables

    async def _localize_mimo_items(
        self,
        bought: list[tuple[genshin.models.MimoShopItem, str]],
        *,
        game_id: int,
        version_id: int,
    ) -> list[tuple[genshin.models.MimoShopItem, str]]:
        if not bought or self.lang == "en-us":
            return bought

        items = await self.get_mimo_shop_items(game_id=game_id, version_id=version_id)
        localized = {item.id: item for item in items}
        return [(localized.get(item.id, item), code) for item, code in bought]

    async def buy_mimo_valuables(
        self, *, game_id: int, version_id: int, scope: MimoBuyScope, keep_points: int
    ) -> list[tuple[genshin.models.MimoShopItem, str]]:
        bought: list[tuple[genshin.models.MimoShopItem, str]] = []

        points = await self.get_mimo_point_count()
        await sleep("mimo_shop")

        items = await self.get_mimo_valuables(game_id=game_id, version_id=version_id, scope=scope)
        await sleep("mimo_shop")

        for item in items:
            if (
                item.status is genshin.models.MimoShopItemStatus.EXCHANGEABLE
                and points - item.cost >= keep_points
            ):
                try:
                    code = await self.buy_mimo_shop_item(
                        item.id, game_id=game_id, version_id=version_id
                    )
                    await sleep("mimo_shop")
                except genshin.GenshinException as e:
                    # Limit reached, insufficient points, out of stock
                    if e.retcode in {-502004, -502005, -502006}:
                        continue
                    raise

                bought.append((item, code))
                points -= item.cost

        return await self._localize_mimo_items(bought, game_id=game_id, version_id=version_id)

    async def snipe_mimo_valuables(
        self,
        items: Sequence[genshin.models.MimoShopItem],
        *,
        game_id: int,
        version_id: int,
        points: int,
        deadline: datetime.datetime,
    ) -> list[tuple[genshin.models.MimoShopItem, str]]:
        """Keep trying to buy the items until they're all bought or the deadline passes.

        Items are "out of stock" until the restock happens, so that error is retried.
        """
        bought: list[tuple[genshin.models.MimoShopItem, str]] = []
        pending = list(items)

        while pending and get_now() < deadline:
            for item in pending.copy():
                if item.cost > points:
                    pending.remove(item)
                    continue

                try:
                    code = await self.buy_mimo_shop_item(
                        item.id, game_id=game_id, version_id=version_id
                    )
                except genshin.GenshinException as e:
                    if e.retcode == -502006:  # Out of stock
                        continue
                    if e.retcode in {-502004, -502005}:  # Limit reached, insufficient points
                        pending.remove(item)
                        continue
                    if not bought:
                        raise
                    capture_exception(e)
                    pending.clear()
                    break

                bought.append((item, code))
                points -= item.cost
                pending.remove(item)

            await sleep("mimo_snipe")

        return await self._localize_mimo_items(bought, game_id=game_id, version_id=version_id)
