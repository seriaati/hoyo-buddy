from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import discord
import genshin
from loguru import logger

from hoyo_buddy import ui
from hoyo_buddy.constants import (
    HB_GAME_TO_GPY_GAME,
    SPONSOR_ACCOMPANY_CHARACTER_LIMIT,
    locale_to_hoyo_lang,
)
from hoyo_buddy.db import HoyoAccount, get_locale
from hoyo_buddy.emojis import CHECK, CLOSE, FREE_CANCELLATION, LEFT, RIGHT
from hoyo_buddy.exceptions import SponsorPerkError
from hoyo_buddy.hoyo.clients.gpy import GenshinClient
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.utils.misc import is_valid_hex_color, shorten_preserving_newlines

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from hoyo_buddy.cogs.accompany import Accompany
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction
    from hoyo_buddy.ui.discord.container import ContainerItem

MAX_GALLERY_ITEMS = 10
MAX_VIDEO_LINKS = 5
MAX_VOICE_TEXT_LENGTH = 500
OVERVIEW_VALUE = "overview"
OVERVIEW_PAGE_SIZE = 8


def get_selected_characters(
    account: HoyoAccount,
    characters: Sequence[genshin.models.AccompanyCharacter],
    *,
    is_supporter: bool,
) -> list[genshin.models.AccompanyCharacter]:
    characters_by_id = {c.info.role_id: c for c in characters}
    return [
        characters_by_id[c["role_id"]]
        for c in account.get_accompany_characters(is_supporter=is_supporter)
        if c["role_id"] in characters_by_id
    ]


def parse_details(raw: Mapping[str, Any]) -> genshin.models.AccompanyCharacterDetails:
    return genshin.models.AccompanyCharacterDetails(
        **raw["info"]["role_info"], stats=raw["info"]["stat"]
    )


class AccompanyState(ui.SessionState):
    account_id: int
    role_id: int
    is_supporter: bool
    overview: bool
    character_page_index: int = 0
    voice_lang: str | None = None
    voice_index: int = 0
    voice_page_index: int = 0
    overview_page_index: int = 0


class AccompanyView(ui.SessionView[AccompanyState]):
    kind = "accompany"
    state_model = AccompanyState
    stores_data = True

    def __init__(
        self,
        *,
        account: HoyoAccount,
        characters: Sequence[genshin.models.AccompanyCharacter],
        character: genshin.models.AccompanyCharacter,
        is_supporter: bool,
        author: discord.User | discord.Member,
        locale: Locale,
        overview: bool = False,
        sid: str | None = None,
        state: AccompanyState | None = None,
    ) -> None:
        if state is None:
            state = AccompanyState(
                author_id=author.id,
                account_id=account.id,
                role_id=character.info.role_id,
                is_supporter=is_supporter,
                overview=overview,
            )
        super().__init__(state, sid=sid, author=author, locale=locale)

        self.account = account
        self.characters = characters
        self._character = character
        self.is_supporter = is_supporter
        self.details: genshin.models.AccompanyCharacterDetails | None = None
        self._raw_details: dict[str, Any] | None = None

    @property
    def character(self) -> genshin.models.AccompanyCharacter:
        return self._character

    @character.setter
    def character(self, character: genshin.models.AccompanyCharacter) -> None:
        self._character = character
        self.state.role_id = character.info.role_id

    @classmethod
    async def restore(cls, sid: str, state: AccompanyState, i: Interaction) -> AccompanyView | None:
        account = await HoyoAccount.get_or_none(id=state.account_id)
        data = await cls.load_data(i, sid)
        if account is None or data is None:
            return None

        locale = await get_locale(i)
        cog = cast("Accompany | None", i.client.get_cog("Accompany"))
        characters = (
            None
            if cog is None
            else await cog.get_game_characters(
                HB_GAME_TO_GPY_GAME[account.game], locale_to_hoyo_lang(locale)
            )
        )
        character = next((c for c in characters or [] if c.info.role_id == state.role_id), None)
        if characters is None or character is None:
            return None

        view = cls(
            account=account,
            characters=characters,
            character=character,
            is_supporter=state.is_supporter,
            author=i.user,
            locale=locale,
            sid=sid,
            state=state,
        )
        view._raw_details = data["details"]
        view.details = None if view._raw_details is None else parse_details(view._raw_details)
        view._rebuild()
        return view

    async def _fetch_details(self) -> None:
        try:
            self._raw_details = dict(
                await self.account.client.get_accompany_character_details(
                    topic_id=self.character.info.topic_id,
                    lang=locale_to_hoyo_lang(self.locale),
                    raw=True,
                )
            )
            self.details = parse_details(self._raw_details)
        except Exception as e:
            logger.debug(f"Failed to fetch accompany character details for {self.account}: {e}")
            self._raw_details = None
            self.details = None

        self.state.voice_lang = (
            next(iter(self.details.voice_scripts), None) if self.details else None
        )
        self.state.voice_index = 0
        self.state.voice_page_index = 0

    def _rebuild(self) -> None:
        self.clear_items()
        if self.state.overview:
            self.add_item(
                AccompanyOverviewContainer(
                    account=self.account,
                    characters=self.characters,
                    page_index=self.state.overview_page_index,
                    character_page_index=self.state.character_page_index,
                    is_supporter=self.is_supporter,
                )
            )
            return

        self.add_item(
            AccompanyContainer(
                account=self.account,
                characters=self.characters,
                character=self.character,
                details=self.details,
                voice_lang=self.state.voice_lang,
                voice_index=self.state.voice_index,
                voice_page_index=self.state.voice_page_index,
                character_page_index=self.state.character_page_index,
                is_supporter=self.is_supporter,
            )
        )

    async def start(self, i: Interaction) -> None:
        if not self.state.overview:
            await self._fetch_details()
        self._rebuild()
        await self.save_data(i, {"details": self._raw_details})
        await self.save(i)
        self.message = await i.edit_original_response(view=self)

    async def update(self, i: Interaction, *, refetch: bool = False) -> None:
        if not i.response.is_done():
            await i.response.defer()

        if refetch:
            await self._fetch_details()
            await self.save_data(i, {"details": self._raw_details})
        self._rebuild()
        self.message = await i.edit_original_response(view=self)


class AccompanyContainer(ui.Container["AccompanyView"]):
    def __init__(
        self,
        *,
        account: HoyoAccount,
        characters: Sequence[genshin.models.AccompanyCharacter],
        character: genshin.models.AccompanyCharacter,
        details: genshin.models.AccompanyCharacterDetails | None,
        voice_lang: str | None,
        voice_index: int,
        voice_page_index: int,
        character_page_index: int,
        is_supporter: bool,
    ) -> None:
        info, profile = character.info, character.profile
        items: list[ContainerItem] = [
            self._build_header(info, details),
            self._build_gallery(profile),
        ]

        if (videos := self._build_videos(profile, details)) is not None:
            items.append(videos)

        if details is not None:
            items.extend(
                (
                    discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
                    self._build_accompany_info(details.accompany_info),
                    discord.ui.Separator(spacing=discord.SeparatorSpacing.small, visible=False),
                    ui.ActionRow(
                        AccompanyNowButton(details=details), ReadPostsButton(details=details)
                    ),
                )
            )

        voice_items = self._build_voice_lines(details, voice_lang, voice_index, voice_page_index)
        if voice_items:
            items.append(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))
            items.extend(voice_items)

        items.extend(
            (
                discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
                *self._build_set_character_items(account, characters, character, is_supporter),
                discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
                ui.ActionRow(
                    CharacterSwitchSelect(
                        characters=characters,
                        current_role_id=info.role_id,
                        page_index=character_page_index,
                    )
                ),
            )
        )

        super().__init__(
            *items,
            accent_color=profile.card_color if is_valid_hex_color(profile.card_color) else None,
        )

    @staticmethod
    def _build_header(
        info: genshin.models.AccompanyCharacterInfo,
        details: genshin.models.AccompanyCharacterDetails | None,
    ) -> ui.TextDisplay:
        if details is None:
            desc: LocaleStr | str = info.game_name
        else:
            desc = LocaleStr(
                key="accompany_header_stats",
                posts=details.feed_info.total_posts,
                fan_arts=details.feed_info.fan_art_posts,
            )
            if details.stats is not None:
                desc = LocaleStr(
                    custom_str="{stats} · {members}",
                    stats=desc,
                    members=LocaleStr(
                        key="accompany_header_members", members=details.stats.members
                    ),
                )

        return ui.TextDisplay(LocaleStr(custom_str="# {name}\n{desc}", name=info.name, desc=desc))

    @staticmethod
    def _build_gallery(
        profile: genshin.models.AccompanyCharacterProfile,
    ) -> discord.ui.MediaGallery:
        gallery = discord.ui.MediaGallery()
        gallery.add_item(media=profile.card_image)
        return gallery

    @staticmethod
    def _build_videos(
        profile: genshin.models.AccompanyCharacterProfile,
        details: genshin.models.AccompanyCharacterDetails | None,
    ) -> ui.TextDisplay | None:
        video_urls = [profile.video]
        if details is not None:
            video_urls.extend(video.video_url for video in details.videos)

        links = " · ".join(
            f"[{index + 1}]({url})"
            for index, url in enumerate(url for url in video_urls[:MAX_VIDEO_LINKS] if url)
        )
        if not links:
            return None
        return ui.TextDisplay(
            LocaleStr(
                custom_str="{label}: {links}",
                label=LocaleStr(key="accompany_videos_label"),
                links=links,
            )
        )

    @staticmethod
    def _build_accompany_info(accompany_info: genshin.models.AccompanyInfo) -> ui.TextDisplay:
        return ui.TextDisplay(
            LocaleStr(
                custom_str="### {title}\n{body}",
                title=LocaleStr(key="accompany_info_title"),
                body=LocaleStr(
                    key="accompany_info_body",
                    days=accompany_info.days,
                    points=accompany_info.points,
                    available_points=accompany_info.available_points,
                    today=CHECK if accompany_info.accompanied_today else CLOSE,
                ),
            )
        )

    @staticmethod
    def _build_voice_lines(
        details: genshin.models.AccompanyCharacterDetails | None,
        voice_lang: str | None,
        voice_index: int,
        voice_page_index: int,
    ) -> list[ContainerItem]:
        if details is None or voice_lang is None:
            return []

        lines = details.voice_scripts.get(voice_lang)
        if not lines:
            return []

        line = lines[min(voice_index, len(lines) - 1)]
        items: list[ContainerItem] = [
            ui.TextDisplay(
                LocaleStr(
                    custom_str="### {title}\n{text}\n\n[{audio}]({url})",
                    title=LocaleStr(key="accompany_voice_lines_title"),
                    text=shorten_preserving_newlines(line.text, MAX_VOICE_TEXT_LENGTH),
                    audio=LocaleStr(key="accompany_voice_audio_label"),
                    url=line.voice_url,
                )
            )
        ]
        if len(details.voice_scripts) > 1:
            items.append(
                ui.ActionRow(VoiceLangSelect(langs=list(details.voice_scripts), current=voice_lang))
            )
        items.append(
            ui.ActionRow(
                VoiceLineSelect(lines=lines, current_index=voice_index, page_index=voice_page_index)
            )
        )
        return items

    @staticmethod
    def _build_set_character_items(
        account: HoyoAccount,
        characters: Sequence[genshin.models.AccompanyCharacter],
        character: genshin.models.AccompanyCharacter,
        is_supporter: bool,
    ) -> tuple[
        ui.TextDisplay, discord.ui.Separator, ui.ActionRow, discord.ui.Separator, ui.Section
    ]:
        selected_role_ids = [
            c["role_id"] for c in account.get_accompany_characters(is_supporter=is_supporter)
        ]
        selected = get_selected_characters(account, characters, is_supporter=is_supporter)
        return (
            ui.TextDisplay(
                LocaleStr(
                    custom_str="### {title}\n{desc}\n-# {hint}",
                    title=LocaleStr(key="accompany_settings_title"),
                    hint=LocaleStr(key="accompany_settings_hint"),
                    desc=LocaleStr(
                        key="accompany_selected_character",
                        character=", ".join(c.info.name for c in selected),
                    )
                    if selected
                    else LocaleStr(key="accompany_view_no_character_set"),
                )
            ),
            discord.ui.Separator(spacing=discord.SeparatorSpacing.small, visible=False),
            ui.ActionRow(
                SetAccompanyCharacterButton(
                    is_supporter=is_supporter,
                    is_selected=character.info.role_id in selected_role_ids,
                    is_full=len(account.accompany_characters) >= SPONSOR_ACCOMPANY_CHARACTER_LIMIT,
                ),
                *(
                    [SponsorAddAccompanyCharacterButton()]
                    if not is_supporter
                    and selected_role_ids
                    and character.info.role_id not in selected_role_ids
                    else []
                ),
            ),
            discord.ui.Separator(spacing=discord.SeparatorSpacing.small, visible=False),
            ui.Section(
                ui.TextDisplay(
                    LocaleStr(
                        custom_str="{emoji} {title}",
                        emoji=FREE_CANCELLATION,
                        title=LocaleStr(key="accompany_button_label"),
                    )
                ),
                accessory=AutoAccompanyToggleButton(
                    current=account.accompany_checkin,
                    disabled=not account.accompany_characters,
                    custom_id="accompany_auto_toggle",
                ),
            ),
        )


class CharacterSwitchSelect(ui.PaginatorSelect["AccompanyView"]):
    def __init__(
        self,
        *,
        characters: Sequence[genshin.models.AccompanyCharacter],
        current_role_id: int | None,
        page_index: int,
    ) -> None:
        options = [
            ui.SelectOption(
                label=LocaleStr(key="notes_overview_option_label"),
                value=OVERVIEW_VALUE,
                default=current_role_id is None,
            ),
            *(
                ui.SelectOption(
                    label=character.info.name,
                    value=f"{character.info.role_id}:{character.info.topic_id}",
                    default=character.info.role_id == current_role_id,
                )
                for character in characters
            ),
        ]
        super().__init__(
            options=options,
            placeholder=LocaleStr(key="accompany_view_character_select_placeholder"),
            custom_id="accompany_character_switch",
        )
        self.page_index = page_index
        self.options = self.process_options()

    async def callback(self, i: Interaction) -> None:
        if "next_page" in self.values:
            self.view.state.character_page_index += 1
            await self.view.update(i)
            return
        if "prev_page" in self.values:
            self.view.state.character_page_index -= 1
            await self.view.update(i)
            return
        if self.values[0] == OVERVIEW_VALUE:
            self.view.state.overview = True
            await self.view.update(i)
            return

        role_id = int(self.values[0].split(":")[0])
        character = next((c for c in self.view.characters if c.info.role_id == role_id), None)
        if character is None:
            return

        self.view.state.overview = False
        self.view.character = character
        await self.view.update(i, refetch=True)


class VoiceLangSelect(ui.Select["AccompanyView"]):
    def __init__(self, *, langs: Sequence[str], current: str) -> None:
        super().__init__(
            options=[
                ui.SelectOption(label=lang, value=lang, default=lang == current)
                for lang in langs[:25]
            ],
            placeholder=LocaleStr(key="accompany_voice_lang_select_placeholder"),
            custom_id="accompany_voice_lang",
        )

    async def callback(self, i: Interaction) -> None:
        self.view.state.voice_lang = self.values[0]
        self.view.state.voice_index = 0
        self.view.state.voice_page_index = 0
        await self.view.update(i)


class VoiceLineSelect(ui.PaginatorSelect["AccompanyView"]):
    def __init__(
        self,
        *,
        lines: Sequence[genshin.models.AccompanyVoiceLine],
        current_index: int,
        page_index: int,
    ) -> None:
        options = [
            ui.SelectOption(
                label=" ".join(line.text.split())[:100] or str(index + 1),
                value=str(index),
                default=index == current_index,
            )
            for index, line in enumerate(lines)
        ]
        super().__init__(
            options=options,
            placeholder=LocaleStr(key="accompany_voice_line_select_placeholder"),
            custom_id="accompany_voice_line",
        )
        self.page_index = page_index
        self.options = self.process_options()

    async def callback(self, i: Interaction) -> None:
        if "next_page" in self.values:
            self.view.state.voice_page_index += 1
            await self.view.update(i)
            return
        if "prev_page" in self.values:
            self.view.state.voice_page_index -= 1
            await self.view.update(i)
            return

        self.view.state.voice_index = int(self.values[0])
        await self.view.update(i)


class AccompanyNowButton(ui.Button["AccompanyView"]):
    def __init__(self, *, details: genshin.models.AccompanyCharacterDetails | None) -> None:
        cant_accompany = details is not None and (
            details.accompany_info.accompanied_today or not details.accompany_info.can_accompany
        )
        super().__init__(
            label=LocaleStr(key="accompany_now_button_label"),
            style=discord.ButtonStyle.success,
            disabled=cant_accompany,
            custom_id="accompany_now",
        )

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)

        account = self.view.account
        character = self.view.character
        result = await account.client.accompany_character(
            role_id=character.info.role_id, topic_id=character.info.topic_id
        )
        embed = account.client.get_accompany_embed(result, character.info.name, self.view.locale)

        await self.view.update(i, refetch=True)
        await i.followup.send(embed=embed, ephemeral=True)


class ReadPostsButton(ui.Button["AccompanyView"]):
    def __init__(self, *, details: genshin.models.AccompanyCharacterDetails) -> None:
        action = GenshinClient.get_accompany_read_action(details)
        super().__init__(
            label=LocaleStr(key="accompany_read_button_label"),
            style=discord.ButtonStyle.primary,
            disabled=action is None or action.done,
            custom_id="accompany_read",
        )
        self.details = details

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)

        client = self.view.account.client
        points = await client.read_accompany_posts(self.details)
        embed = client.get_accompany_embed(
            None, self.view.character.info.name, self.view.locale, read_points=points
        )

        await self.view.update(i, refetch=True)
        await i.followup.send(embed=embed, ephemeral=True)


class SetAccompanyCharacterButton(ui.Button["AccompanyView"]):
    def __init__(self, *, is_supporter: bool, is_selected: bool, is_full: bool) -> None:
        self.is_supporter = is_supporter
        self.is_selected = is_selected

        if not is_supporter:
            label = LocaleStr(key="accompany_set_character_button_label")
            style, disabled = discord.ButtonStyle.primary, is_selected
        elif is_selected:
            label = LocaleStr(key="accompany_remove_character_button_label")
            style, disabled = discord.ButtonStyle.danger, False
        else:
            label = LocaleStr(key="accompany_add_character_button_label")
            style, disabled = discord.ButtonStyle.primary, is_full

        super().__init__(
            label=label, style=style, disabled=disabled, custom_id="accompany_set_character"
        )

    async def callback(self, i: Interaction) -> None:
        account = self.view.account
        info = self.view.character.info
        entry = {"role_id": info.role_id, "topic_id": info.topic_id}

        if not self.is_supporter:
            account.accompany_characters = [entry]
        elif self.is_selected:
            account.accompany_characters = [
                c for c in account.accompany_characters if c["role_id"] != info.role_id
            ]
        else:
            account.accompany_characters = [*account.accompany_characters, entry]

        await account.save(update_fields=("accompany_characters",))
        await self.view.update(i)


class SponsorAddAccompanyCharacterButton(ui.Button["AccompanyView"]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="accompany_add_character_button_label"),
            custom_id="accompany_sponsor_add_character",
        )

    async def callback(self, _: Interaction) -> None:
        raise SponsorPerkError(
            message=LocaleStr(
                key="multi_accompany_sponsor_perk_message", limit=SPONSOR_ACCOMPANY_CHARACTER_LIMIT
            )
        )


class AutoAccompanyToggleButton(ui.EmojiToggleButton["AccompanyView"]):
    async def callback(self, i: Interaction) -> None:
        account = self.view.account
        account.accompany_checkin = not self.current
        await account.save(update_fields=("accompany_checkin",))
        await self.view.update(i)


class AccompanyOverviewContainer(ui.DefaultContainer["AccompanyView"]):
    def __init__(
        self,
        *,
        account: HoyoAccount,
        characters: Sequence[genshin.models.AccompanyCharacter],
        page_index: int,
        character_page_index: int,
        is_supporter: bool,
    ) -> None:
        selected = get_selected_characters(account, characters, is_supporter=is_supporter)
        selected_role_ids = {c.info.role_id for c in selected}
        is_full = is_supporter and len(account.accompany_characters) >= (
            SPONSOR_ACCOMPANY_CHARACTER_LIMIT
        )

        total_pages = max(1, -(-len(characters) // OVERVIEW_PAGE_SIZE))
        page_index = min(page_index, total_pages - 1)
        start = page_index * OVERVIEW_PAGE_SIZE

        rows = [
            ui.Section(
                ui.TextDisplay(f"{index}. {character.info.name}"),
                accessory=AccompanyCharacterToggleButton(
                    character=character,
                    current=character.info.role_id in selected_role_ids,
                    is_supporter=is_supporter,
                    is_full=is_full,
                ),
            )
            for index, character in enumerate(
                characters[start : start + OVERVIEW_PAGE_SIZE], start=start + 1
            )
        ]

        super().__init__(
            ui.TextDisplay(
                LocaleStr(
                    custom_str="# {title}\n{desc}",
                    title=LocaleStr(key="accompany_settings_title"),
                    desc=LocaleStr(
                        key="accompany_selected_character",
                        character=", ".join(c.info.name for c in selected),
                    )
                    if selected
                    else LocaleStr(key="accompany_view_no_character_set"),
                )
            ),
            ui.Section(
                ui.TextDisplay(
                    LocaleStr(
                        custom_str="{emoji} {title}",
                        emoji=FREE_CANCELLATION,
                        title=LocaleStr(key="accompany_button_label"),
                    )
                ),
                accessory=AutoAccompanyToggleButton(
                    current=account.accompany_checkin,
                    disabled=not account.accompany_characters,
                    custom_id="accompany_auto_toggle",
                ),
            ),
            discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
            *rows,
            discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
            ui.ActionRow(
                OverviewPageButton(delta=-1, emoji=LEFT, disabled=page_index == 0),
                ui.Button(
                    label=LocaleStr(
                        key="page_footer", current_page=page_index + 1, total_pages=total_pages
                    ),
                    disabled=True,
                    custom_id="accompany_overview_page",
                ),
                OverviewPageButton(delta=1, emoji=RIGHT, disabled=page_index >= total_pages - 1),
            ),
            discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
            ui.ActionRow(
                CharacterSwitchSelect(
                    characters=characters, current_role_id=None, page_index=character_page_index
                )
            ),
        )


class OverviewPageButton(ui.Button["AccompanyView"]):
    def __init__(self, *, delta: int, emoji: str, disabled: bool) -> None:
        super().__init__(
            emoji=emoji,
            style=discord.ButtonStyle.blurple,
            disabled=disabled,
            custom_id=f"accompany_overview_{'prev' if delta < 0 else 'next'}",
        )
        self.delta = delta

    async def callback(self, i: Interaction) -> None:
        self.view.state.overview_page_index += self.delta
        await self.view.update(i)


class AccompanyCharacterToggleButton(ui.EmojiToggleButton["AccompanyView"]):
    def __init__(
        self,
        *,
        character: genshin.models.AccompanyCharacter,
        current: bool,
        is_supporter: bool,
        is_full: bool,
    ) -> None:
        super().__init__(
            current=current,
            disabled=not current and is_full,
            custom_id=f"accompany_character_toggle_{character.info.role_id}",
        )
        self.character = character
        self.is_supporter = is_supporter

    async def callback(self, i: Interaction) -> None:
        account = self.view.account
        info = self.character.info

        if not self.is_supporter:
            if not self.current and account.get_accompany_characters(is_supporter=False):
                raise SponsorPerkError(
                    message=LocaleStr(
                        key="multi_accompany_sponsor_perk_message",
                        limit=SPONSOR_ACCOMPANY_CHARACTER_LIMIT,
                    )
                )
            account.accompany_characters = (
                [] if self.current else [{"role_id": info.role_id, "topic_id": info.topic_id}]
            )
        elif self.current:
            account.accompany_characters = [
                c for c in account.accompany_characters if c["role_id"] != info.role_id
            ]
        else:
            account.accompany_characters = [
                *account.accompany_characters,
                {"role_id": info.role_id, "topic_id": info.topic_id},
            ]

        await account.save(update_fields=("accompany_characters",))
        await self.view.update(i)
