from __future__ import annotations

from typing import TYPE_CHECKING

from hoyo_buddy.commands.configs import COMMANDS
from hoyo_buddy.db import Settings
from hoyo_buddy.db.utils import get_locale
from hoyo_buddy.ui.hoyo.event_calendar import EventCalendarView
from hoyo_buddy.utils import ephemeral

if TYPE_CHECKING:
    from hoyo_buddy.db import HoyoAccount

    from ..types import Interaction, User


class EventsCommand:
    @staticmethod
    async def run(i: Interaction, *, user: User, account: HoyoAccount | None) -> None:
        await i.response.defer(ephemeral=ephemeral(i))

        settings = await Settings.get(user_id=i.user.id)
        locale = await get_locale(i)

        user = user or i.user
        account = account or await i.client.get_account(
            user.id, games=COMMANDS["events"].games, platform=COMMANDS["events"].platform
        )

        account.client.set_lang(locale)
        data = await EventCalendarView.fetch_data(account)
        calendar = await EventCalendarView.parse_calendar(account.game, data)

        view = EventCalendarView(
            calendar, account, author=i.user, locale=locale, dark_mode=settings.dark_mode
        )
        await view.start(i, data)
