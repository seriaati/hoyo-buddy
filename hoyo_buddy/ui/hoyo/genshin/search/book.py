from __future__ import annotations

from typing import TYPE_CHECKING

import discord.utils as dutils
from seria.utils import shorten

from hoyo_buddy.db import get_locale
from hoyo_buddy.emojis import PROJECT_AMBER
from hoyo_buddy.hoyo.clients.ambr import AmbrAPIClient
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui import Button, ClassicSessionView, Select, SelectOption, SessionState
from hoyo_buddy.utils import ephemeral

if TYPE_CHECKING:
    from ambr.models import BookDetail, BookVolume
    from discord import Member, User

    from hoyo_buddy.embeds import DefaultEmbed
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class BookVolumeState(SessionState):
    book_id: int
    volume_id: int


class BookVolumeUI(ClassicSessionView[BookVolumeState]):
    kind = "gi_search_book"
    state_model = BookVolumeState

    def __init__(
        self,
        book: BookDetail,
        ambr_api_lang: str,
        *,
        author: User | Member,
        locale: Locale,
        state: BookVolumeState | None = None,
        sid: str | None = None,
    ) -> None:
        state = state or BookVolumeState(
            author_id=author.id, book_id=book.id, volume_id=book.volumes[0].id
        )
        super().__init__(state, sid=sid, author=author, locale=locale)

        self.book = book
        self.ambr_api_lang = ambr_api_lang

    @classmethod
    async def restore(cls, sid: str, state: BookVolumeState, i: Interaction) -> BookVolumeUI:
        locale = await get_locale(i)
        async with AmbrAPIClient(locale) as api:
            book = await api.fetch_book_detail(state.book_id)
            view = cls(book, api.lang.value, author=i.user, locale=locale, state=state, sid=sid)
        view._setup_items()
        return view

    @property
    def selected_volume(self) -> BookVolume:
        return next(v for v in self.book.volumes if v.id == self.state.volume_id)

    async def _fetch_volume_embed(self) -> DefaultEmbed:
        async with AmbrAPIClient(self.locale) as api:
            readable = await api.fetch_readable(f"Book{self.selected_volume.story_id}")
            return api.get_volume_embed(self.book, self.selected_volume, readable)

    def _setup_items(self) -> None:
        self.clear_items()
        self.add_item(VolumeSelector(self.book.volumes, self.selected_volume))
        self.add_item(
            Button(
                label="ambr.top",
                url=f"https://ambr.top/{self.ambr_api_lang}/archive/book/{self.book.id}",
                emoji=PROJECT_AMBER,
            )
        )

    async def start(self, i: Interaction) -> None:
        embed = await self._fetch_volume_embed()
        self._setup_items()
        await self.save(i)
        self.message = await i.edit_original_response(embed=embed, view=self)


class VolumeSelector(Select["BookVolumeUI"]):
    def __init__(self, volumes: list[BookVolume], selected_volume: BookVolume) -> None:
        super().__init__(
            placeholder=LocaleStr(key="volume_selector_placeholder"),
            options=[
                SelectOption(
                    label=shorten(volume.name, 100),
                    value=str(volume.id),
                    default=volume.id == selected_volume.id,
                )
                for volume in volumes
            ],
            custom_id="gi_book_volume",
        )
        self.volumes = volumes

    async def callback(self, i: Interaction) -> None:
        view = self.view
        await i.response.defer(ephemeral=ephemeral(i))

        volume = dutils.get(self.volumes, id=int(self.values[0]))
        if volume is None:
            return
        view.state.volume_id = volume.id
        embed = await view._fetch_volume_embed()

        view._setup_items()
        await i.edit_original_response(embed=embed, view=view)
