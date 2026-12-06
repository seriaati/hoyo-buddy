from __future__ import annotations

from typing import TYPE_CHECKING, Any, overload

import enka
from genshin import GenshinException
from genshin.models import PartialGenshinUserStats, RecordCard, StarRailUserStats, ZZZPartialAgent
from loguru import logger
from pydantic import ValidationError

from hoyo_buddy.config import CONFIG
from hoyo_buddy.constants import (
    LOCALE_TO_GI_ENKA_LANG,
    LOCALE_TO_HSR_ENKA_LANG,
    LOCALE_TO_ZZZ_ENKA_LANG,
)
from hoyo_buddy.enums import Game
from hoyo_buddy.hoyo.clients.gpy import GenshinClient
from hoyo_buddy.utils.misc import capture_exception

from ..ui.hoyo.profile.image_settings import save_gi_default_arts
from ..ui.hoyo.profile.view import ProfileView

if TYPE_CHECKING:
    import discord

    from hoyo_buddy.db import HoyoAccount
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.models import HoyolabGICharacter, HoyolabHSRCharacter
    from hoyo_buddy.types import Builds

    from ..ui.hoyo.profile.view import ProfileState

type EnkaData = enka.gi.ShowcaseResponse | enka.hsr.ShowcaseResponse | enka.zzz.ShowcaseResponse
type RawProfileData = dict[str, Any]
"""Raw API responses a profile view is built from, saved so the view can be restored.

Keys: `enka` (showcase), `builds`, `hoyolab_user` and `hoyolab_characters`, each None when
not fetched.
"""


class ProfileCommand:
    def __init__(
        self,
        *,
        uid: int,
        game: Game,
        account: HoyoAccount | None,
        character_ids: list[str | None],
        locale: Locale,
        user: discord.User | discord.Member,
    ) -> None:
        self._uid = uid
        self._game = game
        self._account = account
        self._character_ids = [id_ for id_ in character_ids if id_ is not None]
        self._locale = locale
        self._user = user

        redis_url = CONFIG.redis_url
        if redis_url is None:
            logger.warning("Redis URL is not configured, using in-memory cache for Enka clients")
            self._enka_cache = enka.cache.MemoryCache()
        else:
            self._enka_cache = enka.cache.RedisCache(redis_url)

    @overload
    async def fetch_enka_data(
        self, client: enka.GenshinClient, uid: int, *, enka_hsr_down: bool = ...
    ) -> tuple[enka.gi.ShowcaseResponse | None, dict[str, list[enka.gi.Build]] | None]: ...
    @overload
    async def fetch_enka_data(
        self, client: enka.HSRClient, uid: int, *, enka_hsr_down: bool = ...
    ) -> tuple[enka.hsr.ShowcaseResponse | None, dict[str, list[enka.hsr.Build]] | None]: ...
    @overload
    async def fetch_enka_data(
        self, client: enka.ZZZClient, uid: int, *, enka_hsr_down: bool = ...
    ) -> tuple[enka.zzz.ShowcaseResponse | None, dict[str, list[enka.zzz.Build]] | None]: ...
    async def fetch_enka_data(
        self,
        client: enka.GenshinClient | enka.HSRClient | enka.ZZZClient,
        uid: int,
        *,
        enka_hsr_down: bool = False,
    ) -> tuple[EnkaData | None, Builds | None]:
        try:
            if isinstance(client, enka.HSRClient):
                enka_data = await client.fetch_showcase(uid, use_backup=enka_hsr_down)
            else:
                enka_data = await client.fetch_showcase(uid)
        except (enka.errors.AssetKeyError, ValidationError):
            await client.update_assets()
            if isinstance(client, enka.HSRClient):
                enka_data = await client.fetch_showcase(uid, use_backup=enka_hsr_down)
            else:
                enka_data = await client.fetch_showcase(uid)
        except enka.errors.EnkaAPIError:
            if self._account is None:
                # enka fails and no hoyolab account provided, raise error
                raise
            enka_data = None

        if enka_data is not None and enka_data.owner is not None:
            try:
                builds = await client.fetch_builds(enka_data.owner)
            except Exception as e:
                capture_exception(e)
                builds = None
        else:
            builds = None

        return enka_data, builds

    async def _fetch_raw_enka_data(
        self,
        client: enka.GenshinClient | enka.HSRClient | enka.ZZZClient,
        enka_data: EnkaData | None,
        builds: Builds | None,
        *,
        enka_hsr_down: bool = False,
    ) -> RawProfileData:
        # Served from the Enka cache that fetch_enka_data just filled. The parsed fetch comes
        # first because it also updates assets when the showcase has new content.
        raw: RawProfileData = {"enka": None, "builds": None}
        if enka_data is None:
            return raw

        if isinstance(client, enka.HSRClient):
            raw["enka"] = await client.fetch_showcase(self._uid, raw=True, use_backup=enka_hsr_down)
        else:
            raw["enka"] = await client.fetch_showcase(self._uid, raw=True)

        if builds is not None and enka_data.owner is not None:
            raw["builds"] = await client.fetch_builds(enka_data.owner, raw=True)
        return raw

    async def run_genshin(self) -> ProfileView:
        lang = LOCALE_TO_GI_ENKA_LANG.get(self._locale, enka.gi.Language.ENGLISH)

        async with enka.GenshinClient(lang, cache=self._enka_cache) as client:
            enka_data, builds = await self.fetch_enka_data(client, self._uid)
            raw = await self._fetch_raw_enka_data(client, enka_data, builds)

        if self._account is not None:
            client = self._account.client
            client.set_lang(self._locale)
            try:
                if enka_data is None:
                    raw["hoyolab_user"] = await client.get_partial_genshin_user(self._uid, raw=True)
                raw["hoyolab_characters"] = await client.get_genshin_detailed_characters(
                    self._account.uid, raw=True
                )
            except GenshinException:
                if enka_data is None:
                    # enka and hoyolab both failed, raise error
                    raise

        hoyolab_user, hoyolab_characters = await self._parse_hoyolab_genshin_data(raw)

        gi_characters = [
            *(enka_data.characters if enka_data is not None else []),
            *hoyolab_characters,
        ]
        if gi_characters:
            try:
                await save_gi_default_arts(gi_characters)
            except Exception as e:
                capture_exception(e)

        return self._genshin_view(raw, enka_data, builds, hoyolab_user, hoyolab_characters)

    async def _parse_hoyolab_genshin_data(
        self, raw: RawProfileData
    ) -> tuple[PartialGenshinUserStats | None, list[HoyolabGICharacter]]:
        user = raw.get("hoyolab_user")
        characters = raw.get("hoyolab_characters")
        return (
            None if user is None else PartialGenshinUserStats(**user),
            []
            if characters is None
            else await GenshinClient.parse_hoyolab_gi_characters(characters),
        )

    def _genshin_view(
        self,
        raw: RawProfileData,
        enka_data: enka.gi.ShowcaseResponse | None,
        builds: dict[str, list[enka.gi.Build]] | None,
        hoyolab_user: PartialGenshinUserStats | None,
        hoyolab_characters: list[HoyolabGICharacter],
        *,
        sid: str | None = None,
        state: ProfileState | None = None,
    ) -> ProfileView:
        return ProfileView(
            self._uid,
            self._game,
            character_ids=self._character_ids,
            hoyolab_gi_characters=hoyolab_characters,
            hoyolab_gi_user=hoyolab_user,
            genshin_data=enka_data,
            account=self._account,
            builds=builds,
            owner=enka_data.owner if enka_data is not None else None,
            author=self._user,
            locale=self._locale,
            raw_data=raw,
            sid=sid,
            state=state,
        )

    async def run_hsr(self, *, enka_hsr_down: bool) -> ProfileView:
        lang = LOCALE_TO_HSR_ENKA_LANG.get(self._locale, enka.hsr.Language.ENGLISH)

        async with enka.HSRClient(lang, cache=self._enka_cache, use_enka_icons=False) as client:
            enka_data, builds = await self.fetch_enka_data(
                client, self._uid, enka_hsr_down=enka_hsr_down
            )
            raw = await self._fetch_raw_enka_data(
                client, enka_data, builds, enka_hsr_down=enka_hsr_down
            )

        if self._account is not None:
            client = self._account.client
            client.set_lang(self._locale)

            try:
                if enka_data is None:
                    raw["hoyolab_user"] = await client.get_starrail_user(raw=True)
                raw["hoyolab_characters"] = await client.get_starrail_characters(
                    client.uid, raw=True
                )
            except GenshinException:
                if enka_data is None:
                    # enka and hoyolab both failed, raise error
                    raise

        hoyolab_user, hoyolab_characters = await self._parse_hoyolab_hsr_data(raw)
        return self._hsr_view(raw, enka_data, builds, hoyolab_user, hoyolab_characters)

    async def _parse_hoyolab_hsr_data(
        self, raw: RawProfileData
    ) -> tuple[StarRailUserStats | None, list[HoyolabHSRCharacter]]:
        user = raw.get("hoyolab_user")
        characters = raw.get("hoyolab_characters")
        return (
            None if user is None else StarRailUserStats(**user),
            []
            if characters is None
            else await GenshinClient.parse_hoyolab_hsr_characters(characters),
        )

    def _hsr_view(
        self,
        raw: RawProfileData,
        enka_data: enka.hsr.ShowcaseResponse | None,
        builds: dict[str, list[enka.hsr.Build]] | None,
        hoyolab_user: StarRailUserStats | None,
        hoyolab_characters: list[HoyolabHSRCharacter],
        *,
        sid: str | None = None,
        state: ProfileState | None = None,
    ) -> ProfileView:
        return ProfileView(
            self._uid,
            self._game,
            character_ids=self._character_ids,
            hoyolab_hsr_characters=hoyolab_characters,
            hoyolab_hsr_user=hoyolab_user,
            starrail_data=enka_data,
            account=self._account,
            builds=builds,
            owner=enka_data.owner if enka_data is not None else None,
            author=self._user,
            locale=self._locale,
            raw_data=raw,
            sid=sid,
            state=state,
        )

    async def run_zzz(self) -> ProfileView:
        lang = LOCALE_TO_ZZZ_ENKA_LANG.get(self._locale, enka.zzz.Language.ENGLISH)

        async with enka.ZZZClient(lang, cache=self._enka_cache) as client:
            enka_data, builds = await self.fetch_enka_data(client, self._uid)
            raw = await self._fetch_raw_enka_data(client, enka_data, builds)

        if self._account is not None:
            client = self._account.client
            client.set_lang(self._locale)

            try:
                if enka_data is None:
                    raw["hoyolab_user"] = await client.get_record_cards(raw=True)
                raw["hoyolab_characters"] = await client.get_zzz_agents(raw=True)
            except GenshinException:
                if enka_data is None:
                    # enka and hoyolab both failed, raise error
                    raise

        hoyolab_user, hoyolab_characters = self._parse_hoyolab_zzz_data(raw)
        return self._zzz_view(raw, enka_data, builds, hoyolab_user, hoyolab_characters)

    def _parse_hoyolab_zzz_data(
        self, raw: RawProfileData
    ) -> tuple[RecordCard | None, list[ZZZPartialAgent] | None]:
        record_cards = raw.get("hoyolab_user")
        agents = raw.get("hoyolab_characters")

        user = None
        if record_cards is not None and self._account is not None:
            cards = [RecordCard(**card) for card in record_cards["list"]]
            user = next((card for card in cards if card.uid == self._account.uid), None)

        return user, (
            None if agents is None else [ZZZPartialAgent(**a) for a in agents["avatar_list"]]
        )

    def _zzz_view(
        self,
        raw: RawProfileData,
        enka_data: enka.zzz.ShowcaseResponse | None,
        builds: dict[str, list[enka.zzz.Build]] | None,
        hoyolab_user: RecordCard | None,
        hoyolab_characters: list[ZZZPartialAgent] | None,
        *,
        sid: str | None = None,
        state: ProfileState | None = None,
    ) -> ProfileView:
        return ProfileView(
            self._uid,
            self._game,
            character_ids=self._character_ids,
            account=self._account,
            zzz_data=enka_data,
            hoyolab_zzz_characters=hoyolab_characters,
            hoyolab_zzz_user=hoyolab_user,
            author=self._user,
            locale=self._locale,
            builds=builds,
            owner=enka_data.owner if enka_data is not None else None,
            raw_data=raw,
            sid=sid,
            state=state,
        )

    async def restore(self, raw: RawProfileData, *, sid: str, state: ProfileState) -> ProfileView:
        """Rebuild a profile view from the raw data it was first built from."""
        enka_raw = raw.get("enka")
        builds_raw = raw.get("builds")

        if self._game is Game.GENSHIN:
            lang = LOCALE_TO_GI_ENKA_LANG.get(self._locale, enka.gi.Language.ENGLISH)
            async with enka.GenshinClient(lang) as client:
                enka_data = None if enka_raw is None else client.parse_showcase(enka_raw)
                builds = None if builds_raw is None else client.parse_builds(builds_raw)
            user, characters = await self._parse_hoyolab_genshin_data(raw)
            return self._genshin_view(
                raw, enka_data, builds, user, characters, sid=sid, state=state
            )

        if self._game is Game.STARRAIL:
            lang = LOCALE_TO_HSR_ENKA_LANG.get(self._locale, enka.hsr.Language.ENGLISH)
            async with enka.HSRClient(lang, use_enka_icons=False) as client:
                enka_data = None if enka_raw is None else client.parse_showcase(enka_raw)
                builds = None if builds_raw is None else client.parse_builds(builds_raw)
            user, characters = await self._parse_hoyolab_hsr_data(raw)
            return self._hsr_view(raw, enka_data, builds, user, characters, sid=sid, state=state)

        lang = LOCALE_TO_ZZZ_ENKA_LANG.get(self._locale, enka.zzz.Language.ENGLISH)
        async with enka.ZZZClient(lang) as client:
            enka_data = None if enka_raw is None else client.parse_showcase(enka_raw)
            builds = None if builds_raw is None else client.parse_builds(builds_raw)
        user, characters = self._parse_hoyolab_zzz_data(raw)
        return self._zzz_view(raw, enka_data, builds, user, characters, sid=sid, state=state)
