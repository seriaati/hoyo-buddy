from __future__ import annotations

from typing import TYPE_CHECKING, Any

import genshin

from hoyo_buddy import ui
from hoyo_buddy.db import HoyoAccount, get_locale
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.l10n import LocaleStr

if TYPE_CHECKING:
    from collections.abc import Mapping

    import discord

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class WebEventsState(ui.SessionState):
    account_id: int


class WebEventsView(ui.ClassicSessionView[WebEventsState]):
    kind = "web_events"
    state_model = WebEventsState
    stores_data = True

    def __init__(
        self,
        account: HoyoAccount,
        *,
        author: discord.User | discord.Member,
        locale: Locale,
        sid: str | None = None,
        state: WebEventsState | None = None,
    ) -> None:
        if state is None:
            state = WebEventsState(author_id=author.id, account_id=account.id)
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.account = account

    @classmethod
    async def restore(cls, sid: str, state: WebEventsState, i: Interaction) -> WebEventsView | None:
        data = await cls.load_data(i, sid)
        account = await HoyoAccount.get_or_none(id=state.account_id)
        if data is None or account is None:
            return None

        await account.fetch_related("notif_settings")
        view = cls(account, author=i.user, locale=await get_locale(i), sid=sid, state=state)
        view._add_items(cls._parse_events(data))
        return view

    @staticmethod
    def _parse_events(data: Mapping[str, Any]) -> list[genshin.models.WebEvent]:
        return [genshin.models.WebEvent(**event) for event in data["list"]]

    @staticmethod
    def get_event_embed(event: genshin.models.WebEvent, locale: Locale) -> DefaultEmbed:
        embed = DefaultEmbed(locale, title=event.name, description=event.description, url=event.url)
        embed.set_image(url=event.banner)
        embed.set_author(
            name=f"{event.start_time.strftime('%Y/%m/%d')} - {event.end_time.strftime('%Y/%m/%d')}"
        )
        return embed

    def _add_items(self, events: list[genshin.models.WebEvent]) -> None:
        self.add_item(EventSelector(events=events))
        self.add_item(NotifyToggle(current_toggle=self.account.notif_settings.web_events))

    async def start(self, i: Interaction) -> None:
        await self.account.fetch_related("notif_settings")
        client = self.account.client
        client.set_lang(self.locale)
        data = await client.get_web_events(raw=True)
        await self.save_data(i, dict(data))

        events = self._parse_events(data)
        if not events:
            msg = "No events found."
            raise ValueError(msg)

        self._add_items(events)
        await self.save(i)
        await i.response.send_message(embed=self.get_event_embed(events[0], self.locale), view=self)

        self.message = await i.original_response()


class EventSelector(ui.Select[WebEventsView]):
    def __init__(self, events: list[genshin.models.WebEvent]) -> None:
        options = [ui.SelectOption(label=event.name, value=str(event.id)) for event in events]
        super().__init__(options=options, custom_id="web_events_select")
        self.events = events

    def get_event(self, value: str) -> genshin.models.WebEvent:
        event = next((event for event in self.events if str(event.id) == value), None)
        if event is None:
            msg = f"Cannot get event with id {value}"
            raise ValueError(msg)
        return event

    async def callback(self, i: Interaction) -> None:
        embed = self.view.get_event_embed(self.get_event(self.values[0]), self.view.locale)
        await i.response.edit_message(embed=embed)


class NotifyToggle(ui.ToggleButton[WebEventsView]):
    def __init__(self, *, current_toggle: bool) -> None:
        super().__init__(
            current_toggle,
            LocaleStr(key="web_events_notify_toggle_label"),
            custom_id="web_events_notify",
        )

    async def callback(self, i: Interaction) -> None:
        await super().callback(i)
        self.view.account.notif_settings.web_events = self.current_toggle
        await self.view.account.notif_settings.save(update_fields=("web_events",))
