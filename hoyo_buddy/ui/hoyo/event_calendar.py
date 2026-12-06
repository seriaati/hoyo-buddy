from __future__ import annotations

import copy
import itertools
from typing import TYPE_CHECKING, Any, ClassVar, TypeAlias

import genshin
import hb_data
from seria.utils import create_bullet_list

from hoyo_buddy import ui
from hoyo_buddy.constants import BLOCK_COLORS
from hoyo_buddy.db import HoyoAccount, draw_locale, get_locale
from hoyo_buddy.draw.main_funcs import draw_block_list_card
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.enums import Game
from hoyo_buddy.exceptions import FeatureNotImplementedError
from hoyo_buddy.l10n import LocaleStr, TimeRemainingStr, UnlocksInStr
from hoyo_buddy.models import DrawInput, SingleBlock
from hoyo_buddy.models.zzz_event import ZZZEventCalendar, ZZZGachaEventWeapon, ZZZWeaponGachaEvent

if TYPE_CHECKING:
    from collections.abc import Sequence

    import discord

    from hoyo_buddy.bot import HoyoBuddy
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


EventItem: TypeAlias = genshin.models.Event | genshin.models.HSREvent | genshin.models.ZZZEvent
ChallengeItem: TypeAlias = genshin.models.Event | genshin.models.HSRChallenge
GICalendarItem: TypeAlias = genshin.models.Banner | genshin.models.Event
HSRCalendarItem: TypeAlias = (
    genshin.models.EventWarp | genshin.models.HSREvent | genshin.models.HSRChallenge
)
ZZZGachaEvent: TypeAlias = (
    genshin.models.ZZZCharacterGachaEvent | genshin.models.ZZZWeaponGachaEvent
)
ZZZCalendarItem: TypeAlias = genshin.models.ZZZEvent | ZZZGachaEvent
CalendarItem: TypeAlias = HSRCalendarItem | GICalendarItem | ZZZCalendarItem
Calendar: TypeAlias = (
    genshin.models.GenshinEventCalendar | genshin.models.HSREventCalendar | ZZZEventCalendar
)


def event_not_started(item: CalendarItem) -> bool:
    if isinstance(item, HSRCalendarItem):
        return item.time_info is not None and item.time_info.now < item.time_info.start
    if isinstance(item, ZZZCalendarItem):
        return item.seconds_until_start > 0
    if isinstance(item, genshin.models.Banner):
        return False
    return item.status == 1


def event_is_finished(item: EventItem | ChallengeItem) -> bool:
    # HSR
    if isinstance(item, genshin.models.HSREvent):
        return item.all_finished or (
            item.type is genshin.models.HSREventType.DOUBLE_REWARDS and item.current_progress == 0
        )
    if isinstance(item, genshin.models.HSRChallenge):
        return item.current_progress == item.total_progress

    # ZZZ
    if isinstance(item, genshin.models.ZZZEvent):
        return item.status is genshin.models.ZZZEventStatus.COMPLETED
    if isinstance(item, ZZZGachaEvent):
        return item.status is genshin.models.ZZZGachaEventStatus.COMPLETED

    # Genshin
    if item.abyss_detail is not None:
        return item.abyss_detail.total_star == item.abyss_detail.max_star
    if item.theater_detail is not None:
        return item.theater_detail.max_round == 10
    return item.is_finished


def get_option_desc(item: CalendarItem, cur_game_version: str | None = None) -> LocaleStr:
    if event_not_started(item):
        return LocaleStr(key="unopened", mi18n_game=Game.GENSHIN)

    finished = False
    if isinstance(item, EventItem | ChallengeItem) and event_is_finished(item):
        finished = True

    if isinstance(item, GICalendarItem):
        seconds = item.countdown_seconds
    elif isinstance(item, ZZZCalendarItem):
        seconds = item.seconds_until_end
    elif item.time_info is None:
        return LocaleStr(key="going", mi18n_game=Game.GENSHIN)
    elif (
        isinstance(item, genshin.models.EventWarp)
        and cur_game_version is not None
        and item.version != cur_game_version
    ):
        return UnlocksInStr(item.time_info.start - item.time_info.now)
    else:
        seconds = item.time_info.end - item.time_info.now

    if finished:
        return LocaleStr(
            custom_str="{fin} | {time}",
            fin=LocaleStr(key="notes-card.gi.expedition-finished"),
            time=TimeRemainingStr(seconds),
        )
    return TimeRemainingStr(seconds)


def get_duration_str(banner_or_event: CalendarItem) -> str:
    if isinstance(banner_or_event, GICalendarItem):
        if banner_or_event.start_time is None or banner_or_event.end_time is None:
            return ""
        return f"{banner_or_event.start_time.strftime('%Y-%m-%d')} ~ {banner_or_event.end_time.strftime('%Y-%m-%d')}"

    if isinstance(banner_or_event, ZZZCalendarItem):
        return f"{banner_or_event.start.strftime('%Y-%m-%d')} ~ {banner_or_event.end.strftime('%Y-%m-%d')}"

    if banner_or_event.time_info is None:
        return ""

    start = banner_or_event.time_info.start
    end = banner_or_event.time_info.end
    return f"{start.strftime('%Y-%m-%d')} ~ {end.strftime('%Y-%m-%d')}"


class EventCalendarState(ui.SessionState):
    account_id: int
    dark_mode: bool
    selected: tuple[str, str] | None = None
    """Custom ID of the selector and the value picked in it, None while the overview is shown."""


class EventCalendarView(ui.SessionView[EventCalendarState]):
    kind = "event_calendar"
    state_model = EventCalendarState
    stores_data = True

    def __init__(
        self,
        calendar: Calendar,
        account: HoyoAccount,
        *,
        dark_mode: bool,
        author: discord.User | discord.Member,
        locale: Locale,
        sid: str | None = None,
        state: EventCalendarState | None = None,
    ) -> None:
        if state is None:
            state = EventCalendarState(
                author_id=author.id, account_id=account.id, dark_mode=dark_mode
            )
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.calendar = calendar
        self.account = account
        self.dark_mode = dark_mode
        self._rows: list[list[ItemSelector]] = []

        if isinstance(calendar, genshin.models.GenshinEventCalendar):
            banners: list[genshin.models.Banner] = []
            banners.extend(calendar.character_banners)
            banners.extend(calendar.weapon_banners)
            self._rows.append([BannerSelector(banners)])
        elif isinstance(calendar, genshin.models.HSREventCalendar):
            warps: list[genshin.models.EventWarp] = []
            warps.extend(calendar.character_warps)
            warps.extend(calendar.light_cone_warps)
            self._rows.append([BannerSelector(warps, cur_game_version=calendar.cur_game_version)])
        else:
            gacha_events: list[ZZZGachaEvent] = []
            gacha_events.extend(calendar.characters)
            gacha_events.extend(calendar.weapons)
            self._rows.append([BannerSelector(gacha_events)])

        if calendar.events:
            self._rows.append([EventSelector(calendar.events)])
        if calendar.challenges:
            self._rows.append([ChallengeSelector(calendar.challenges)])

    @classmethod
    async def restore(
        cls, sid: str, state: EventCalendarState, i: Interaction
    ) -> EventCalendarView | None:
        data = await cls.load_data(i, sid)
        account = await HoyoAccount.get_or_none(id=state.account_id)
        if data is None or account is None:
            return None

        view = cls(
            await cls.parse_calendar(account.game, data),
            account,
            dark_mode=state.dark_mode,
            author=i.user,
            locale=await get_locale(i),
            sid=sid,
            state=state,
        )
        # Selectors build their embeds from the view, so they have to be in it first
        view.render(view.embed)
        if state.selected is not None:
            custom_id, value = state.selected
            selector: ItemSelector = view.get_item(custom_id)
            selector.mark_selected(value)
            view.render(selector.get_value_embed(value))
        return view

    @staticmethod
    async def fetch_data(account: HoyoAccount) -> dict[str, Any]:
        """Fetch the raw calendar data, see `parse_calendar`."""
        client = account.client
        if account.game is Game.GENSHIN:
            return {"calendar": await client.get_genshin_event_calendar(account.uid, raw=True)}
        if account.game is Game.STARRAIL:
            return {"calendar": await client.get_starrail_event_calendar(raw=True)}
        if account.game is Game.ZZZ:
            return {
                "events": await client.get_zzz_event_calendar(account.uid, raw=True),
                "gacha": await client.get_zzz_gacha_calendar(account.uid, raw=True),
            }
        raise FeatureNotImplementedError(game=account.game)

    @staticmethod
    async def parse_calendar(game: Game, data: dict[str, Any]) -> Calendar:
        # Validators edit nested dicts in place, and the raw data may still have to be saved
        data = copy.deepcopy(data)
        if game is Game.GENSHIN:
            return genshin.models.GenshinEventCalendar(**data["calendar"])
        if game is Game.STARRAIL:
            return genshin.models.HSREventCalendar(**data["calendar"])

        events = [genshin.models.ZZZEvent(**item) for item in data["events"]["activity_list"]]
        gacha_calendar = genshin.models.ZZZGachaCalendar(**data["gacha"])

        async with hb_data.ZZZClient() as d_client:
            weapon_names = {weapon.id: weapon.name for weapon in d_client.get_weapons()}

        weapon_banners: list[ZZZWeaponGachaEvent] = []
        for banner in gacha_calendar.weapons:
            banner_weapons: list[ZZZGachaEventWeapon] = []

            for weapon in banner.weapons:
                name = weapon_names.get(weapon.id, "???")
                banner_weapons.append(
                    ZZZGachaEventWeapon.model_construct(
                        _fields_set=weapon.__pydantic_fields_set__, **weapon.model_dump(), name=name
                    )
                )

            weapon_banners.append(
                ZZZWeaponGachaEvent.model_construct(
                    _fields_set=banner.__pydantic_fields_set__,
                    **banner.model_dump(exclude={"weapons"}),
                    weapons=banner_weapons,
                )
            )

        return ZZZEventCalendar(
            events=events, characters=gacha_calendar.characters, weapons=weapon_banners
        )

    @property
    def embed(self) -> DefaultEmbed:
        in_progress: list[EventItem | ChallengeItem] = [
            event
            for event in list(self.calendar.events) + list(self.calendar.challenges)
            if not event_is_finished(event) and not event_not_started(event)
        ]
        names: list[str] = []
        for event in in_progress:
            if isinstance(event, ChallengeItem):
                name = ChallengeSelector.get_option_name(event)
                if isinstance(name, LocaleStr):
                    name = name.translate(self.locale)
                names.append(name)
            else:
                names.append(event.name)

        return DefaultEmbed(
            self.locale,
            title=LocaleStr(key="going", mi18n_game=Game.GENSHIN),
            description=create_bullet_list(names),
        )

    async def draw_rewards_card(
        self, bot: HoyoBuddy, event: EventItem | genshin.models.HSRChallenge
    ) -> discord.File:
        if isinstance(event, genshin.models.ZZZEvent):
            blocks = [
                SingleBlock(
                    icon="https://api.hakush.in/zzz/UI/IconCurrency.webp",
                    bottom_text=f"{event.obtained_monochromes}/{event.max_monochromes}",
                    bg_color=BLOCK_COLORS[self.dark_mode][5],
                )
            ]
        else:
            blocks = [
                SingleBlock(
                    icon=i.icon,
                    bottom_text=str(i.num) if i.num > 0 else "-",
                    bg_color=BLOCK_COLORS[self.dark_mode].get(
                        i.rarity, BLOCK_COLORS[self.dark_mode][1]
                    ),
                )
                for i in event.rewards
            ]

        return await draw_block_list_card(
            DrawInput(
                dark_mode=self.dark_mode,
                locale=draw_locale(self.locale, self.account),
                session=bot.session,
                executor=bot.executor,
                loop=bot.loop,
                filename="rewards.webp",
            ),
            list(itertools.batched(blocks, 4)),
        )

    def render(self, embed: discord.Embed) -> None:
        self.clear_items()
        self.add_item(ui.EmbedContainer(embed, *itertools.starmap(ui.ActionRow, self._rows)))

    async def start(self, i: Interaction, data: dict[str, Any]) -> None:
        await self.save_data(i, data)
        self.render(self.embed)
        await self.save(i)
        await i.followup.send(view=self)
        self.message = await i.original_response()


class ItemSelector(ui.Select[EventCalendarView]):
    action: ClassVar[str]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(custom_id=self.action, **kwargs)

    def mark_selected(self, value: str) -> None:
        for row in self.view._rows:
            for item in row:
                item.reset_options_defaults()
        self.update_options_defaults(values=[value])
        self.view.state.selected = (self.action, value)

    def get_value_embed(self, value: str) -> DefaultEmbed:
        """The embed shown after picking `value`."""
        raise NotImplementedError

    async def callback(self, _: Interaction) -> None:
        self.mark_selected(self.values[0])


class BannerSelector(ItemSelector):
    action = "event_calendar_banner"

    def __init__(
        self,
        banners: Sequence[genshin.models.Banner]
        | Sequence[genshin.models.EventWarp]
        | Sequence[ZZZGachaEvent],
        *,
        cur_game_version: str | None = None,
    ) -> None:
        super().__init__(
            placeholder=LocaleStr(key="banner_selector_placeholder"),
            options=[
                ui.SelectOption(
                    label=self.get_option_name(b),
                    description=get_option_desc(b, cur_game_version=cur_game_version),
                    value=self.get_banner_id(b),
                )
                for b in banners
            ],
        )
        self.banners = banners

    @staticmethod
    def get_banner_id(
        banner: genshin.models.Banner | genshin.models.EventWarp | ZZZGachaEvent,
    ) -> str:
        if isinstance(banner, ZZZGachaEvent):
            if isinstance(banner, genshin.models.ZZZCharacterGachaEvent):
                return "_".join(str(i.id) for i in banner.characters)
            return "_".join(str(i.id) for i in banner.weapons)
        return str(banner.id)

    @staticmethod
    def get_option_name(
        banner: genshin.models.Banner | genshin.models.EventWarp | ZZZGachaEvent,
    ) -> str:
        if isinstance(banner, genshin.models.Banner):
            return banner.name

        if isinstance(banner, genshin.models.ZZZWeaponGachaEvent):
            return " / ".join(i.name for i in banner.weapons if i.rarity == "S")  # pyright: ignore[reportAttributeAccessIssue]
        if isinstance(banner, genshin.models.ZZZCharacterGachaEvent):
            return " / ".join(i.name or "???" for i in banner.characters if i.rarity == "S")

        items = list(banner.characters) + list(banner.light_cones)
        return " / ".join(i.name for i in items if i.rarity == 5)

    def get_embed(
        self, banner: genshin.models.Banner | genshin.models.EventWarp | ZZZGachaEvent
    ) -> DefaultEmbed:
        return DefaultEmbed(
            self.view.locale,
            title=self.get_option_name(banner),
            description=get_duration_str(banner),
        ).set_image(url="attachment://banner_items.webp")

    def _get_banner(
        self, banner_id: str
    ) -> genshin.models.Banner | genshin.models.EventWarp | ZZZGachaEvent:
        banner = next((b for b in self.banners if self.get_banner_id(b) == banner_id), None)
        if banner is None:
            msg = f"Banner with ID {banner_id} not found."
            raise ValueError(msg)
        return banner

    def get_value_embed(self, value: str) -> DefaultEmbed:
        return self.get_embed(self._get_banner(value))

    async def draw_banner_items(
        self,
        bot: HoyoBuddy,
        banner: genshin.models.Banner | genshin.models.EventWarp | ZZZGachaEvent,
    ) -> discord.File:
        if isinstance(banner, genshin.models.Banner):
            banner_items = list(banner.characters) + list(banner.weapons)
        elif isinstance(banner, genshin.models.EventWarp):
            banner_items = list(banner.characters) + list(banner.light_cones)
        else:  # ruff:ignore[collapsible-else-if]
            if isinstance(banner, genshin.models.ZZZCharacterGachaEvent):
                banner_items = banner.characters
            else:
                banner_items = banner.weapons

        blocks = [
            SingleBlock(icon=i.icon, bg_color=BLOCK_COLORS[self.view.dark_mode][i.rarity])
            for i in banner_items
        ]
        return await draw_block_list_card(
            DrawInput(
                dark_mode=self.view.dark_mode,
                locale=draw_locale(self.view.locale, self.view.account),
                session=bot.session,
                executor=bot.executor,
                loop=bot.loop,
                filename="banner_items.webp",
            ),
            list(itertools.batched(blocks, 4)),
        )

    async def callback(self, i: Interaction) -> None:
        await super().callback(i)
        await self.set_loading_state(i)

        banner = self._get_banner(self.values[0])
        file_ = await self.draw_banner_items(i.client, banner)
        self.view.render(self.get_embed(banner))
        await self.unset_loading_state(i, attachments=[file_])


class EventSelector(ItemSelector):
    action = "event_calendar_event"

    def __init__(
        self,
        events: Sequence[genshin.models.Event]
        | Sequence[genshin.models.HSREvent]
        | Sequence[genshin.models.ZZZEvent],
    ) -> None:
        super().__init__(
            placeholder=LocaleStr(key="events_view_ann_select_placeholder"),
            options=[
                ui.SelectOption(label=e.name, description=get_option_desc(e), value=str(e.id))
                for e in events
            ],
        )
        self.events = events

    def get_embed(self, event: EventItem) -> DefaultEmbed:
        if event_is_finished(event):
            status_str = LocaleStr(key="notes-card.gi.expedition-finished")
        elif event_not_started(event):
            status_str = LocaleStr(key="unopened", mi18n_game=Game.GENSHIN)
        else:
            status_str = LocaleStr(key="going", mi18n_game=Game.GENSHIN)

        event_description = "" if isinstance(event, ZZZCalendarItem) else event.description

        embed = (
            DefaultEmbed(
                self.view.locale,
                title=event.name,
                description=f"{get_duration_str(event)}\n\n{event_description}",
            )
            .set_image(url="attachment://rewards.webp")
            .add_field(
                name=LocaleStr(key="finished_status_field_name"), value=status_str, inline=False
            )
        )

        if (
            isinstance(event, genshin.models.Event)
            and (exp_detail := event.exploration_detail) is not None
        ):
            embed.add_field(
                name=LocaleStr(key="exploration_progress", mi18n_game=Game.GENSHIN),
                value=f"{exp_detail.explored_percentage}%",
                inline=False,
            )

        remaining = None
        total = None

        if (
            isinstance(event, genshin.models.HSREvent)
            and event.type == genshin.models.HSREventType.DOUBLE_REWARDS
        ):
            remaining = event.current_progress
            total = event.total_progress

        if (
            isinstance(event, genshin.models.Event)
            and (double_detail := event.double_reward_detail) is not None
        ):
            remaining = double_detail.remaining
            total = double_detail.total

        if remaining is not None and total is not None:
            embed.add_field(
                name=LocaleStr(key="double_act_text", mi18n_game=Game.STARRAIL),
                value=f"{remaining}/{total}",
                inline=False,
            )

        if self._has_rewards(event):
            embed.add_field(
                name=LocaleStr(key="reward_overview", mi18n_game=Game.GENSHIN),
                value="",
                inline=False,
            )
        return embed

    @staticmethod
    def _has_rewards(event: EventItem) -> bool:
        return isinstance(event, genshin.models.ZZZEvent) or bool(event.rewards)

    def _get_event(self, value: str) -> EventItem:
        event_id = int(value)
        event = next((e for e in self.events if e.id == event_id), None)
        if event is None:
            msg = f"Event with ID {event_id} not found."
            raise ValueError(msg)
        return event

    def get_value_embed(self, value: str) -> DefaultEmbed:
        event = self._get_event(value)
        embed = self.get_embed(event)
        return embed if self._has_rewards(event) else embed.set_image(url=None)

    async def callback(self, i: Interaction) -> None:
        await super().callback(i)
        await self.set_loading_state(i)

        event = self._get_event(self.values[0])
        embed = self.get_value_embed(self.values[0])
        if self._has_rewards(event):
            file_ = await self.view.draw_rewards_card(i.client, event)
            self.view.render(embed)
            await self.unset_loading_state(i, attachments=[file_])
        else:
            self.view.render(embed)
            await self.unset_loading_state(i, attachments=[])


class ChallengeSelector(ItemSelector):
    action = "event_calendar_challenge"

    def __init__(
        self, challenges: Sequence[genshin.models.HSRChallenge] | Sequence[genshin.models.Event]
    ) -> None:
        super().__init__(
            placeholder=LocaleStr(key="challenge_selector_placeholder"),
            options=[
                ui.SelectOption(
                    label=self.get_option_name(c),
                    description=get_option_desc(c),
                    value=self.get_option_value(c),
                )
                for c in challenges
            ],
        )
        self.challenges = challenges

    @staticmethod
    def get_option_name(challenge: ChallengeItem) -> LocaleStr | str:
        if isinstance(challenge, genshin.models.Event):
            name = challenge.name
            if challenge.abyss_detail is not None:
                name = f"{name} ({challenge.abyss_detail.max_star}/{challenge.abyss_detail.total_star})"
            if challenge.theater_detail is not None:
                name = f"{name} ({challenge.theater_detail.max_round or '-'}/10)"
            return name

        if challenge.type is genshin.models.ChallengeType.MOC:
            key = "memory_of_chaos"
        elif challenge.type is genshin.models.ChallengeType.PURE_FICTION:
            key = "pure_fiction"
        elif challenge.type is genshin.models.ChallengeType.APC_SHADOW:
            key = "apocalyptic_shadow"
        elif challenge.type is genshin.models.ChallengeType.ANOMALY_ARBITRATION:
            key = "anomaly_arbitration"
        else:
            key = None

        name = challenge.name if key is None else LocaleStr(key=key, append=f": {challenge.name}")
        return LocaleStr(
            custom_str="{name} ({star}/{max_star})",
            name=name,
            star=challenge.current_progress,
            max_star=challenge.total_progress,
        )

    @staticmethod
    def get_option_value(challenge: ChallengeItem) -> str:
        if isinstance(challenge, genshin.models.Event):
            return str(challenge.type)
        return str(challenge.id)

    def get_embed(self, challenge: ChallengeItem) -> DefaultEmbed:
        star = None
        max_star = None
        act = None

        if isinstance(challenge, genshin.models.HSRChallenge):
            star = challenge.current_progress
            max_star = challenge.total_progress
        elif challenge.type == "ActTypeTower":
            if challenge.abyss_detail is None:
                msg = "Abyss detail not found."
                raise ValueError(msg)
            star = challenge.abyss_detail.total_star
            max_star = challenge.abyss_detail.max_star
        elif challenge.type == "ActTypeRoleCombat":
            if challenge.theater_detail is None:
                msg = "Theater detail not found."
                raise ValueError(msg)
            act = challenge.theater_detail.max_round

        embed = DefaultEmbed(
            self.view.locale,
            title=self.get_option_name(challenge),
            description=get_duration_str(challenge),
        ).set_image(url="attachment://rewards.webp")
        if star is not None and max_star is not None:
            embed.add_field(
                name=LocaleStr(key="music_grade", mi18n_game=Game.GENSHIN),
                value=f"{star}/{max_star}",
                inline=False,
            )
        if act is not None:
            embed.add_field(
                name=LocaleStr(key="deepest_arrive", mi18n_game=Game.GENSHIN),
                value=LocaleStr(
                    key="role_combat_round_count", mi18n_game=Game.GENSHIN, n=act or "-"
                ),
                inline=False,
            )
        if challenge.rewards:
            embed.add_field(
                name=LocaleStr(key="reward_overview", mi18n_game=Game.GENSHIN),
                value="",
                inline=False,
            )
        return embed

    def _get_challenge(self, id_: str) -> ChallengeItem:
        challenge = next((c for c in self.challenges if self.get_option_value(c) == id_), None)
        if challenge is None:
            msg = f"Challenge with id {id_} not found."
            raise ValueError(msg)
        return challenge

    def get_value_embed(self, value: str) -> DefaultEmbed:
        challenge = self._get_challenge(value)
        embed = self.get_embed(challenge)
        return embed if challenge.rewards else embed.set_image(url=None)

    async def callback(self, i: Interaction) -> None:
        await super().callback(i)
        await self.set_loading_state(i)

        challenge = self._get_challenge(self.values[0])
        embed = self.get_value_embed(self.values[0])
        if challenge.rewards:
            file_ = await self.view.draw_rewards_card(i.client, challenge)
            self.view.render(embed)
            await self.unset_loading_state(i, attachments=[file_])
        else:
            self.view.render(embed)
            await self.unset_loading_state(i, attachments=[])
