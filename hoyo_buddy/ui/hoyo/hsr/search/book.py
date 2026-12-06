from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hoyo_buddy.db import get_locale
from hoyo_buddy.exceptions import InvalidQueryError
from hoyo_buddy.hoyo.clients.yatta import YattaAPIClient
from hoyo_buddy.ui import ClassicSessionView, Select, SelectOption, SessionState
from hoyo_buddy.utils import ephemeral

if TYPE_CHECKING:
    from discord import Member, User

    from hoyo_buddy.embeds import DefaultEmbed
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.l10n import LocaleStr
    from hoyo_buddy.types import Interaction


class BookState(SessionState):
    book_id: str
    series_id: str | None = None
    """Shown series, None for the first one."""


class BookUI(ClassicSessionView[BookState]):
    kind = "hsr_search_book"
    state_model = BookState

    def __init__(
        self,
        book_id: str,
        *,
        author: User | Member,
        locale: Locale,
        state: BookState | None = None,
        sid: str | None = None,
    ) -> None:
        state = state or BookState(author_id=author.id, book_id=book_id)
        super().__init__(state, sid=sid, author=author, locale=locale)

        self.series_embeds: dict[str, DefaultEmbed] = {}

    @classmethod
    async def restore(cls, sid: str, state: BookState, i: Interaction) -> BookUI:
        view = cls(state.book_id, author=i.user, locale=await get_locale(i), state=state, sid=sid)
        await view._load()
        return view

    async def _load(self) -> None:
        async with YattaAPIClient(self.locale) as api:
            try:
                book_id = int(self.state.book_id)
            except ValueError as e:
                raise InvalidQueryError from e

            book_detail = await api.fetch_book_detail(book_id)
            self.series_embeds = {
                str(series.id): api.get_book_series_embed(book_detail, series)
                for series in book_detail.series
            }
        if book_detail.series:
            selected = self.state.series_id or str(book_detail.series[0].id)
            self.add_item(
                SeriesSelector(
                    options=[
                        SelectOption(
                            label=series.name,
                            value=str(series.id),
                            default=str(series.id) == selected,
                        )
                        for series in book_detail.series
                    ]
                )
            )

    async def start(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))
        await self._load()

        embed = next(iter(self.series_embeds.values()), None)
        await self.save(i)
        await i.edit_original_response(embed=embed, view=self)


class SeriesSelector(Select["BookUI"]):
    def __init__(
        self, *, placeholder: LocaleStr | str | None = None, options: list[SelectOption]
    ) -> None:
        super().__init__(placeholder=placeholder, options=options, custom_id="hsr_book_series")

    async def callback(self, i: Interaction) -> Any:
        self.update_options_defaults()
        self.view.state.series_id = self.values[0]
        await i.response.edit_message(embed=self.view.series_embeds[self.values[0]], view=self.view)
