from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from discord import ButtonStyle

from hoyo_buddy.constants import UID_TZ_OFFSET, WEEKDAYS
from hoyo_buddy.db import get_dyk, get_locale
from hoyo_buddy.draw.main_funcs import draw_farm_card
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.emojis import BELL_OUTLINE, GENSHIN_CITY_EMOJIS
from hoyo_buddy.enums import GenshinCity
from hoyo_buddy.hoyo.farm_data import FarmDataFetcher
from hoyo_buddy.l10n import EnumStr, LocaleStr, WeekdayStr
from hoyo_buddy.models import DrawInput
from hoyo_buddy.ui import Button, ClassicSessionView, Select, SelectOption, SessionState
from hoyo_buddy.utils import ephemeral, get_now

if TYPE_CHECKING:
    from discord import Member, User

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class FarmState(SessionState):
    dark_mode: bool
    weekday: int
    city: GenshinCity = GenshinCity.MONDSTADT


class FarmView(ClassicSessionView[FarmState]):
    kind = "farm"
    state_model = FarmState

    def __init__(
        self,
        uid: int | None,
        *,
        dark_mode: bool,
        author: User | Member,
        locale: Locale,
        sid: str | None = None,
        state: FarmState | None = None,
    ) -> None:
        if state is None:
            state = FarmState(
                author_id=author.id, dark_mode=dark_mode, weekday=self._determine_weekday(uid)
            )
        super().__init__(state, sid=sid, author=author, locale=locale)
        self._add_items()

    @property
    def _weekday(self) -> int:
        return self.state.weekday

    @_weekday.setter
    def _weekday(self, value: int) -> None:
        self.state.weekday = value

    @property
    def _city(self) -> GenshinCity:
        return self.state.city

    @_city.setter
    def _city(self, value: GenshinCity) -> None:
        self.state.city = value

    @classmethod
    async def restore(cls, sid: str, state: FarmState, i: Interaction) -> FarmView:
        return cls(
            None,
            dark_mode=state.dark_mode,
            author=i.user,
            locale=await get_locale(i),
            sid=sid,
            state=state,
        )

    @staticmethod
    def _determine_weekday(uid: int | None) -> int:
        for uid_start, offset in UID_TZ_OFFSET.items():
            if str(uid).startswith(uid_start):
                return (get_now() + timedelta(hours=offset)).weekday()
        return get_now().weekday()

    def _add_items(self) -> None:
        self.add_item(WeekdaySelect(self._weekday))
        self.add_item(CitySelect(self._city))
        self.add_item(ReminderButton())

    async def start(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))
        await self.save(i)
        await i.edit_original_response(view=self, **await self.get_message_kwargs(i))
        self.message = await i.original_response()

    async def get_message_kwargs(self, i: Interaction) -> dict[str, Any]:
        content = await get_dyk(i)

        if self._weekday == 6:
            embed = DefaultEmbed(
                self.locale,
                title=LocaleStr(key="farm_view.sundays"),
                description=LocaleStr(key="farm_view.happy_farming"),
            )
            return {"embed": embed, "attachments": [], "content": content}

        draw_input = DrawInput(
            dark_mode=self.state.dark_mode,
            locale=self.locale,
            session=i.client.session,
            filename="farm.webp",
            executor=i.client.executor,
            loop=i.client.loop,
        )
        file_ = await draw_farm_card(
            draw_input, await FarmDataFetcher.fetch(self._weekday, city=self._city)
        )
        return {"attachments": [file_], "embed": None, "content": content}


class WeekdaySelect(Select[FarmView]):
    def __init__(self, current: int) -> None:
        super().__init__(
            placeholder=LocaleStr(key="farm_view.weekday_select.placeholder"),
            options=[
                SelectOption(
                    label=WeekdayStr(weekday), value=str(weekday), default=weekday == current
                )
                for weekday in WEEKDAYS
            ],
            custom_id="farm_weekday",
            row=0,
        )

    async def callback(self, i: Interaction) -> None:
        self.view._weekday = int(self.values[0])
        await self.set_loading_state(i)
        await self.unset_loading_state(i, **await self.view.get_message_kwargs(i))


class ReminderButton(Button[FarmView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="farm_view.set_reminder"),
            style=ButtonStyle.green,
            emoji=BELL_OUTLINE,
            custom_id="farm_reminder",
            row=4,
        )

    async def callback(self, i: Interaction) -> None:
        embed = DefaultEmbed(
            self.view.locale, description=LocaleStr(key="farm_view.set_reminder.embed.description")
        )
        await i.response.send_message(embed=embed, ephemeral=True)


class CitySelect(Select[FarmView]):
    def __init__(self, current: GenshinCity) -> None:
        super().__init__(
            placeholder=LocaleStr(key="farm_view.city_select.placeholder"),
            options=[
                SelectOption(
                    label=EnumStr(city),
                    value=city.value,
                    emoji=GENSHIN_CITY_EMOJIS[city],
                    default=city == current,
                )
                for city in GenshinCity
            ],
            custom_id="farm_city",
            row=1,
        )

    async def callback(self, i: Interaction) -> None:
        self.view._city = GenshinCity(self.values[0])
        await self.set_loading_state(i)
        await self.unset_loading_state(i, **await self.view.get_message_kwargs(i))
