from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from hoyo_buddy import ui
from hoyo_buddy.constants import PLANET_MATCH_LOCALE
from hoyo_buddy.emojis import ADD, PETIT_PLANET_COIN
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui.hoyo.planet_market import (
    MarketOption,
    ShopSearchModal,
    get_market_str,
    get_no_results_embed,
    parse_shop_value,
    search_shop_items,
)
from hoyo_buddy.utils import get_now

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hoyo_buddy.db.models import HoyoAccount, PlanetAlerts
    from hoyo_buddy.types import Interaction

    from .view import RemindersView  # ruff:ignore[unused-import]

WISHLIST_LIMIT = 15
LOGIN_REMINDER_HOURS = (1, 2, 3, 6, 9, 12)
MAX_CROP_PRICE = 10_000


class AlertToggle(ui.ToggleButton["RemindersView"]):
    def __init__(self, alerts: PlanetAlerts, attr: str, *, label: LocaleStr) -> None:
        super().__init__(getattr(alerts, attr), label, custom_id=f"reminders_planet_{attr}")
        self.alerts = alerts
        self.attr = attr

    async def callback(self, i: Interaction) -> None:
        await super().callback(i)
        setattr(self.alerts, self.attr, self.current_toggle)
        await self.alerts.save(update_fields=(self.attr,))


class LoginReminderToggle(AlertToggle):
    def __init__(self, alerts: PlanetAlerts) -> None:
        super().__init__(alerts, "login_reminder", label=LocaleStr(key="reminder_toggle"))

    async def callback(self, i: Interaction) -> None:
        await super().callback(i)
        await schedule_login_check(self.alerts)


class LoginReminderHoursSelect(ui.Select["RemindersView"]):
    def __init__(self, alerts: PlanetAlerts) -> None:
        super().__init__(
            options=[
                ui.SelectOption(
                    label=LocaleStr(key="planet_alerts_hours_before", hours=hours),
                    value=str(hours),
                    default=hours == alerts.login_reminder_hours,
                )
                for hours in LOGIN_REMINDER_HOURS
            ],
            custom_id="reminders_planet_login_hours",
        )
        self.alerts = alerts

    async def callback(self, i: Interaction) -> None:
        self.alerts.login_reminder_hours = int(self.values[0])
        await self.alerts.save(update_fields=("login_reminder_hours",))
        await schedule_login_check(self.alerts)
        await self.view.update(i)


async def schedule_login_check(alerts: PlanetAlerts) -> None:
    """Check on the next run, which finds out when the reset is and schedules the reminder."""
    alerts.next_login_check = get_now()
    alerts.login_check_failures = 0
    await alerts.save(update_fields=("next_login_check", "login_check_failures"))


class AddWishButton(ui.Button["RemindersView"]):
    def __init__(self, *, disabled: bool) -> None:
        super().__init__(
            label=LocaleStr(key="planet_alerts_add_item"),
            emoji=ADD,
            style=discord.ButtonStyle.blurple,
            disabled=disabled,
            custom_id="reminders_planet_add_wish",
        )

    async def callback(self, i: Interaction) -> None:
        view = self.view
        modal = ShopSearchModal(title=get_market_str("search_btn"))
        modal.translate(view.locale)
        await i.response.send_modal(modal)
        if await modal.wait():
            return

        client = view.account.client
        client.set_lang(view.locale)
        query = modal.query.value
        matches = await search_shop_items(client, view.account.uid, query)
        if not matches:
            await i.followup.send(embed=get_no_results_embed(view.locale), ephemeral=True)
            return
        view.state.planet_matches = matches
        await view.update(i)


class WishMatchSelect(ui.PaginatorSelect["RemindersView"]):
    def __init__(self, matches: Sequence[MarketOption]) -> None:
        super().__init__(
            options=[ui.SelectOption(label=match.label, value=match.value) for match in matches],
            placeholder=LocaleStr(key="planet_alerts_pick_item"),
            custom_id="reminders_planet_match",
        )

    async def callback(self, i: Interaction) -> None:
        view = self.view
        if self.update_page():
            await i.response.edit_message(view=view)
            return

        value = self.selected_values[0]
        match = next(match for match in view.state.planet_matches if match.value == value)
        await i.response.defer()

        match_name = await self._get_match_name(view.account, value)
        alerts = await view.get_planet_alerts()
        is_added = any(wish["match_name"] == match_name for wish in alerts.wishlist)
        if not is_added and len(alerts.wishlist) < WISHLIST_LIMIT:
            alerts.wishlist.append({"name": match.label, "match_name": match_name})
            await alerts.save(update_fields=("wishlist",))

        view.state.planet_matches = []
        await view.update(i)

    @staticmethod
    async def _get_match_name(account: HoyoAccount, value: str) -> str:
        category, item_ids = parse_shop_value(value)
        client = account.client
        client.set_lang(PLANET_MATCH_LOCALE)
        items = await client.get_planet_market_options(category, uid=account.uid)
        return next(item.name for item in items if item.id in item_ids)


class RemoveWishSelect(ui.Select["RemindersView"]):
    def __init__(self, alerts: PlanetAlerts) -> None:
        super().__init__(
            placeholder=LocaleStr(key="planet_alerts_remove_item"),
            options=[
                ui.SelectOption(label=wish["name"], value=wish["match_name"])
                for wish in alerts.wishlist
            ],
            custom_id="reminders_planet_remove_wish",
        )
        self.alerts = alerts

    async def callback(self, i: Interaction) -> None:
        self.alerts.wishlist = [
            wish for wish in self.alerts.wishlist if wish["match_name"] != self.values[0]
        ]
        await self.alerts.save(update_fields=("wishlist",))
        await self.view.update(i)


class CropTargetModal(ui.Modal):
    price: ui.Label[ui.TextInput] = ui.Label(
        text=LocaleStr(key="planet_alerts_target_price"),
        description=LocaleStr(key="planet_alerts_target_price_desc"),
        component=ui.TextInput(is_digit=True, min_value=0, max_value=MAX_CROP_PRICE),
    )


class CropTargetSelect(ui.Select["RemindersView"]):
    def __init__(self, alerts: PlanetAlerts, crops: Sequence[MarketOption]) -> None:
        super().__init__(
            placeholder=LocaleStr(key="planet_alerts_set_target"),
            options=[ui.SelectOption(label=crop.label, value=crop.value) for crop in crops],
            custom_id="reminders_planet_crop_target",
        )
        self.alerts = alerts
        self.crops = {crop.value: crop.label for crop in crops}

    async def callback(self, i: Interaction) -> None:
        item_id = self.values[0]
        name = self.crops[item_id]
        target = self.alerts.crop_targets.get(item_id)

        modal = CropTargetModal(title=name)
        if target is not None:
            modal.price.component.default = str(target["price"])
        modal.translate(self.view.locale)
        await i.response.send_modal(modal)
        if await modal.wait():
            return

        alerts = await self.view.get_planet_alerts()
        price = int(modal.price.value)
        if price:
            alerts.crop_targets[item_id] = {"name": name, "price": price}
        else:
            alerts.crop_targets.pop(item_id, None)
        # A new target should alert again even if the old one already did
        alerts.notified.pop(f"crop:{item_id}", None)
        await alerts.save(update_fields=("crop_targets", "notified"))
        await self.view.update(i)


class PlanetAlertsContainer(ui.DefaultContainer["RemindersView"]):
    def __init__(
        self,
        account: HoyoAccount,
        alerts: PlanetAlerts,
        *,
        crops: Sequence[MarketOption],
        matches: Sequence[MarketOption],
    ) -> None:
        super().__init__(
            ui.TextDisplay(
                LocaleStr(
                    custom_str="# {title}\n{desc}",
                    title=LocaleStr(key="planet_alerts_title"),
                    desc=LocaleStr(key="planet_alerts_desc"),
                )
            )
        )
        self._add_login_reminder(alerts)
        self._add_wishlist(alerts, matches)
        self._add_crops(alerts, crops)

        self.add_item(discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small))
        if not account.collect_market:
            self.add_item(ui.TextDisplay(LocaleStr(key="planet_alerts_needs_collection")))
        elif not account.share_star_code:
            self.add_item(ui.TextDisplay(LocaleStr(key="planet_alerts_needs_star_code")))
        else:
            self.add_item(ui.TextDisplay(LocaleStr(key="planet_alerts_all_planets")))

    def _add_section(self, key: str, lines: Sequence[str] = ()) -> None:
        self.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))
        self.add_item(
            ui.TextDisplay(
                LocaleStr(
                    custom_str="### {title}\n{desc}{lines}",
                    title=LocaleStr(key=f"planet_alerts_{key}_title"),
                    desc=LocaleStr(key=f"planet_alerts_{key}_desc", limit=WISHLIST_LIMIT),
                    lines="".join(f"\n- {line}" for line in lines),
                )
            )
        )

    def _add_login_reminder(self, alerts: PlanetAlerts) -> None:
        self._add_section("login")
        self.add_item(ui.ActionRow(LoginReminderToggle(alerts)))
        self.add_item(ui.ActionRow(LoginReminderHoursSelect(alerts)))

    def _add_wishlist(self, alerts: PlanetAlerts, matches: Sequence[MarketOption]) -> None:
        self._add_section("wishlist", [wish["name"] for wish in alerts.wishlist])
        self.add_item(
            ui.ActionRow(
                AlertToggle(alerts, "wishlist_enabled", label=LocaleStr(key="reminder_toggle")),
                AddWishButton(disabled=len(alerts.wishlist) >= WISHLIST_LIMIT),
            )
        )
        if matches:
            self.add_item(ui.ActionRow(WishMatchSelect(matches)))
        if alerts.wishlist:
            self.add_item(ui.ActionRow(RemoveWishSelect(alerts)))

    def _add_crops(self, alerts: PlanetAlerts, crops: Sequence[MarketOption]) -> None:
        self._add_section(
            "crops",
            [
                f"{target['name']}: {PETIT_PLANET_COIN} ≥ {target['price']:,}"
                for target in alerts.crop_targets.values()
            ],
        )
        self.add_item(
            ui.ActionRow(
                AlertToggle(alerts, "crops_enabled", label=LocaleStr(key="reminder_toggle")),
                AlertToggle(
                    alerts,
                    "crop_period_reminder",
                    label=LocaleStr(key="planet_alerts_crop_period_toggle"),
                ),
            )
        )
        if options := self._get_crop_options(alerts, crops):
            self.add_item(ui.ActionRow(CropTargetSelect(alerts, options)))

    @staticmethod
    def _get_crop_options(
        alerts: PlanetAlerts, crops: Sequence[MarketOption]
    ) -> list[MarketOption]:
        """Get this week's crops, plus ones from other weeks that already have a target."""
        options = {crop.value: crop for crop in crops}
        for item_id, target in alerts.crop_targets.items():
            options.setdefault(item_id, MarketOption(label=target["name"], value=item_id))
        return list(options.values())[:25]
