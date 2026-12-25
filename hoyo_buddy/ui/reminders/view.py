from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

import discord
import pydantic

from hoyo_buddy import ui
from hoyo_buddy.commands.configs import COMMANDS
from hoyo_buddy.db import get_locale
from hoyo_buddy.db.models import FarmNotify, HoyoAccount, PlanetAlerts
from hoyo_buddy.db.models.notif_settings import AccountNotifSettings
from hoyo_buddy.emojis import get_game_emoji
from hoyo_buddy.enums import Game
from hoyo_buddy.exceptions import NoAccountFoundError
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui.hoyo.planet_market import MarketOption, fetch_crop_options
from hoyo_buddy.ui.reminders import notes
from hoyo_buddy.ui.reminders.farm import FarmReminderContainer, get_farm_item_names
from hoyo_buddy.ui.reminders.notes import ReminderContainer
from hoyo_buddy.ui.reminders.planet import PlanetAlertsContainer
from hoyo_buddy.ui.reminders.web_events import WebEventsReminderContainer

if TYPE_CHECKING:
    from collections.abc import Iterable

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class ReminderCategory(StrEnum):
    NOTES = "reminder_settings_title"
    FARM = "farm_reminder_title"
    PETIT_PLANET = "planet_alerts_title"
    WEB_EVENTS = "web_events_reminder_title"


CATEGORY_GAMES: dict[ReminderCategory, Iterable[Game]] = {
    ReminderCategory.NOTES: notes.SUPPORT_GAMES,
    ReminderCategory.FARM: COMMANDS["farm reminder"].games or (),
    ReminderCategory.PETIT_PLANET: (Game.PETIT_PLANET,),
    ReminderCategory.WEB_EVENTS: COMMANDS["web-events"].games or (),
}


class CategorySelect(ui.Select["RemindersView"]):
    def __init__(self, current: ReminderCategory) -> None:
        super().__init__(
            options=[
                ui.SelectOption(
                    label=LocaleStr(key=category.value),
                    value=category.value,
                    default=category == current,
                )
                for category in ReminderCategory
            ],
            custom_id="reminders_category_select",
        )

    async def callback(self, i: Interaction) -> None:
        self.view.category = ReminderCategory(self.values[0])
        await self.view.update(i)


class AccountSelect(ui.Select["RemindersView"]):
    def __init__(self, *, current: HoyoAccount, accounts: list[HoyoAccount]) -> None:
        super().__init__(
            placeholder=LocaleStr(key="account_select_placeholder"),
            options=[
                ui.SelectOption(
                    label=str(account),
                    value=str(account.id),
                    emoji=get_game_emoji(account.game),
                    default=current.id == account.id,
                )
                for account in accounts
            ],
            custom_id="reminders_account_select",
        )
        self.accounts = accounts

    async def callback(self, i: Interaction) -> None:
        self.view.account = next(acc for acc in self.accounts if str(acc.id) == self.values[0])
        await self.view.update(i)


class RemindersState(ui.SessionState):
    category: ReminderCategory = ReminderCategory.NOTES
    account_id: int | None = None
    show_command_hint: bool = False
    """Whether the menu was opened from another command, so it points to /reminders."""
    planet_crops: list[MarketOption] | None = None
    planet_matches: list[MarketOption] = pydantic.Field(default_factory=list)
    """Results of the last shop item search."""


class RemindersView(ui.SessionView[RemindersState]):
    kind = "reminders"
    state_model = RemindersState

    def __init__(
        self,
        *,
        author: discord.User | discord.Member,
        locale: Locale,
        account: HoyoAccount | None = None,
        show_command_hint: bool = False,
        sid: str | None = None,
        state: RemindersState | None = None,
    ) -> None:
        """Reminders hub.

        Args:
            author: The user who invoked the view.
            locale: The locale to render in.
            account: The account to select first, if it's one of the user's.
            show_command_hint: Whether to point to /reminders, when opened from another command.
            sid: The session ID, when restoring.
            state: The session state, when restoring.
        """
        if state is None:
            state = RemindersState(author_id=author.id, show_command_hint=show_command_hint)
        super().__init__(state, sid=sid, author=author, locale=locale)

        self.accounts: list[HoyoAccount] = []
        self.account: HoyoAccount
        if account is not None:
            self.account = account

    @property
    def category(self) -> ReminderCategory:
        return self.state.category

    @category.setter
    def category(self, value: ReminderCategory) -> None:
        self.state.category = value

    @classmethod
    async def restore(cls, sid: str, state: RemindersState, i: Interaction) -> RemindersView | None:
        account = (
            None if state.account_id is None else await HoyoAccount.get_or_none(id=state.account_id)
        )
        view = cls(author=i.user, locale=await get_locale(i), account=account, sid=sid, state=state)
        try:
            await view._render(i)
        except NoAccountFoundError:
            return None
        return view

    async def _set_accounts(self, user_id: int) -> None:
        all_accounts = await HoyoAccount.filter(user_id=user_id)
        if self.state.account_id is None:
            # Not every game has notes reminders, so open the first category the user can use
            self.category = next(
                (
                    category
                    for category in ReminderCategory
                    if any(acc.game in CATEGORY_GAMES[category] for acc in all_accounts)
                ),
                self.category,
            )

        games = CATEGORY_GAMES[self.category]
        accounts = [acc for acc in all_accounts if acc.game in games]
        if not accounts:
            raise NoAccountFoundError(games)

        self.accounts = accounts
        if not hasattr(self, "account") or self.account not in accounts:
            self.account = next((acc for acc in accounts if acc.current), accounts[0])

    async def _get_container(self, i: Interaction) -> ui.Container:
        if self.category is ReminderCategory.NOTES:
            return await ReminderContainer.for_account(self.account)

        if self.category is ReminderCategory.FARM:
            farm_notify, _ = await FarmNotify.get_or_create(account=self.account)
            item_names = get_farm_item_names(
                farm_notify.item_ids, autofill=i.client.search_autofill, locale=self.locale
            )
            return FarmReminderContainer(farm_notify=farm_notify, item_names=item_names)

        if self.category is ReminderCategory.WEB_EVENTS:
            notif_settings, _ = await AccountNotifSettings.get_or_create(account=self.account)
            return WebEventsReminderContainer(notif_settings=notif_settings)

        if self.category is ReminderCategory.PETIT_PLANET:
            if self.state.planet_crops is None:
                client = self.account.client
                client.set_lang(self.locale)
                self.state.planet_crops = await fetch_crop_options(client, self.account.uid)
            return PlanetAlertsContainer(
                self.account,
                await self.get_planet_alerts(),
                crops=self.state.planet_crops,
                matches=self.state.planet_matches,
            )

        msg = f"Unknown reminder category: {self.category}"
        raise ValueError(msg)

    async def get_planet_alerts(self) -> PlanetAlerts:
        alerts, _ = await PlanetAlerts.get_or_create(account=self.account)
        return alerts

    async def update(self, i: Interaction) -> None:
        if not i.response.is_done():
            await i.response.defer(ephemeral=True)

        await self._render(i)
        await self.save(i)
        self.message = await i.edit_original_response(view=self)

    async def _render(self, i: Interaction) -> None:
        await self._set_accounts(i.user.id)
        if self.state.account_id != self.account.id:
            self.state.planet_crops = None
            self.state.planet_matches = []
        self.state.account_id = self.account.id

        container = await self._get_container(i)
        container.add_item(
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large)
        )
        container.add_item(
            ui.ActionRow(AccountSelect(current=self.account, accounts=self.accounts))
        )
        container.add_item(
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small)
        )
        container.add_item(ui.ActionRow(CategorySelect(self.category)))
        if self.state.show_command_hint:
            hint = LocaleStr(key="menu_command_hint", command="</reminders>")
            container.add_item(ui.TextDisplay(LocaleStr(custom_str="-# {hint}", hint=hint)))

        self.clear_items()
        self.add_item(container)
