from __future__ import annotations

import asyncio
import datetime
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple

from discord.utils import format_dt
from loguru import logger

from hoyo_buddy.bot.error_handler import get_error_embed
from hoyo_buddy.db.models import PlanetAlerts, PlanetCropPrice, PlanetShopStock
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.emojis import PETIT_PLANET_COIN
from hoyo_buddy.enums import Locale
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.utils import get_now, sleep

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hoyo_buddy.bot import HoyoBuddy
    from hoyo_buddy.db.models.planet_market import PlanetOffer
    from hoyo_buddy.embeds import ErrorEmbed

MAX_CONCURRENT_ACCOUNTS = 10
OFFERS_PER_ALERT = 2
CROP_PERIOD_REMINDER_TIME = datetime.timedelta(days=1)
MAX_LOGIN_CHECK_FAILURES = 6


class Alert(NamedTuple):
    title: LocaleStr
    embed: DefaultEmbed | ErrorEmbed
    notified: dict[str, str]
    """Entries to add to `PlanetAlerts.notified` once the alert is sent."""


class AlertChecker:
    def __init__(self, bot: HoyoBuddy, alerts: PlanetAlerts) -> None:
        self.bot = bot
        self.alerts = alerts
        self.account = alerts.account
        self.locale = self.account.user.settings.locale or Locale.american_english

        now = get_now()
        self.notified = {
            key: until
            for key, until in alerts.notified.items()
            if datetime.datetime.fromisoformat(until) > now
        }

    async def run(self) -> None:
        if self.alerts.wishlist_enabled and self.alerts.wishlist:
            await self._send(await self._check_wishlist())
        if self.alerts.crops_enabled and self.alerts.crop_targets:
            await self._send(await self._check_crop_targets())
        if self.alerts.crop_period_reminder:
            await self._send(await self._check_crop_period())
        if (
            self.alerts.login_reminder
            and self.alerts.next_login_check is not None
            and self.alerts.next_login_check <= get_now()
        ):
            await self._check_login(self.alerts.next_login_check)
            await sleep("notes_check")

    async def _send(self, alert: Alert | None) -> bool:
        """Send an alert, returns whether it doesn't have to be sent again."""
        if alert is None:
            return True

        alert.embed.add_acc_info(self.account, blur=False)
        alert.embed.set_footer(text=LocaleStr(key="notif.embed.footer"))
        # The title is in the content because mobile notifications don't show embeds
        _, errored = await self.bot.dm_user(
            self.account.user.id, content=alert.title.translate(self.locale), embed=alert.embed
        )
        if errored:
            return False

        self.notified |= alert.notified
        self.alerts.notified = self.notified
        await self.alerts.save(update_fields=("notified",))
        return True

    async def _get_offers(
        self, own: Sequence[PlanetCropPrice] | Sequence[PlanetShopStock], **filters: int | str
    ) -> list[PlanetOffer]:
        if not own or not (self.account.collect_market and self.account.share_star_code):
            return []
        return await type(own[0]).get_offers(
            self.account, own[0].server, amount=OFFERS_PER_ALERT, **filters
        )

    def _format_places(self, own_price: int | None, offers: Sequence[PlanetOffer]) -> list[str]:
        lines: list[str] = []
        if own_price is not None:
            own_planet = LocaleStr(key="planet_alert_own_planet").translate(self.locale)
            lines.append(f"- {PETIT_PLANET_COIN} **{own_price:,}** · {own_planet}")
        lines.extend(
            f"- {PETIT_PLANET_COIN} **{offer.price:,}** · `{offer.star_code}`" for offer in offers
        )
        return lines

    async def _check_wishlist(self) -> Alert | None:
        own_stock = await PlanetShopStock.get_own(self.account)
        own_by_name = {item.name: item for item in own_stock}

        lines: list[str] = []
        notified: dict[str, str] = {}
        for wish in self.alerts.wishlist:
            name = wish["match_name"]
            own_key, others_key = f"own_shop:{name}", f"other_shops:{name}"
            if own_key in self.notified:
                continue

            own_item = own_by_name.get(name)
            if own_item is not None:
                notified[own_key] = own_item.expires_at.isoformat()
                lines += [f"**{wish['name']}**", *self._format_places(own_item.price, ())]
                continue

            if others_key in self.notified:
                continue
            offers = await self._get_offers(own_stock, name=name)
            if offers:
                notified[others_key] = offers[0].expires_at.isoformat()
                lines += [f"**{wish['name']}**", *self._format_places(None, offers)]

        if not lines:
            return None
        embed = DefaultEmbed(self.locale, description="\n".join(lines))
        return Alert(LocaleStr(key="planet_alert_wishlist_title"), embed, notified)

    async def _check_crop_targets(self) -> Alert | None:
        own_crops = await PlanetCropPrice.get_own(self.account)
        own_by_id = {str(crop.item_id): crop for crop in own_crops}

        lines: list[str] = []
        notified: dict[str, str] = {}
        for item_id, target in self.alerts.crop_targets.items():
            key = f"crop:{item_id}"
            if key in self.notified:
                continue

            own_crop = own_by_id.get(item_id)
            if own_crop is not None and own_crop.price < target["price"]:
                own_crop = None
            offers = await self._get_offers(
                own_crops, item_id=int(item_id), price__gte=target["price"]
            )

            expiry_times = [offer.expires_at for offer in offers]
            if own_crop is not None:
                expiry_times.append(own_crop.expires_at)
            if not expiry_times:
                continue

            notified[key] = min(expiry_times).isoformat()
            own_price = None if own_crop is None else own_crop.price
            lines += [
                f"**{target['name']}** (≥ {target['price']:,})",
                *self._format_places(own_price, offers),
            ]

        if not lines:
            return None
        embed = DefaultEmbed(self.locale, description="\n".join(lines))
        return Alert(LocaleStr(key="planet_alert_crops_title"), embed, notified)

    async def _check_crop_period(self) -> Alert | None:
        own_crops = await PlanetCropPrice.get_own(self.account)
        if not own_crops or "crop_period" in self.notified:
            return None

        ends_at = own_crops[0].period_ends_at
        if ends_at - get_now() > CROP_PERIOD_REMINDER_TIME:
            return None

        embed = DefaultEmbed(
            self.locale,
            description=LocaleStr(
                key="planet_alert_crop_period_desc", time=format_dt(ends_at, "R")
            ),
        )
        return Alert(
            LocaleStr(key="planet_alert_crop_period_title"),
            embed,
            {"crop_period": ends_at.isoformat()},
        )

    async def _check_login(self, check_time: datetime.datetime) -> None:
        client = self.account.client
        client.use_proxy = True
        try:
            market = await client.get_planet_market(self.account.uid)
        except Exception as e:
            await self._handle_login_check_error(e)
            return

        reset_time = market.goods_countdown.refresh_time
        remind_time = reset_time - datetime.timedelta(hours=self.alerts.login_reminder_hours)
        if get_now() >= remind_time:
            if not market.goods_countdown.logged_in and "login" not in self.notified:
                embed = DefaultEmbed(
                    self.locale,
                    description=LocaleStr(
                        key="planet_alert_login_desc", time=format_dt(reset_time, "R")
                    ),
                )
                title = LocaleStr(key="planet_alert_login_title")
                if not await self._send(Alert(title, embed, {"login": reset_time.isoformat()})):
                    return
            remind_time += datetime.timedelta(days=1)

        await self._set_next_login_check(check_time, remind_time)

    async def _update_alerts(self, **changes: Any) -> None:
        await PlanetAlerts.filter(account_id=self.account.id).update(**changes)

    async def _set_next_login_check(
        self, check_time: datetime.datetime, next_time: datetime.datetime
    ) -> None:
        # Changing the reminder settings also sets the next check, which must not be overwritten
        await PlanetAlerts.filter(account_id=self.account.id, next_login_check=check_time).update(
            next_login_check=next_time, login_check_failures=0
        )

    async def _handle_login_check_error(self, e: Exception) -> None:
        # Logging in to the market sometimes fails for no reason, so it's retried on the next runs
        failures = self.alerts.login_check_failures + 1
        await self._update_alerts(login_check_failures=failures)
        if failures < MAX_LOGIN_CHECK_FAILURES:
            logger.warning(f"Login check of {self.account} failed: {e!r}")
            return

        embed, recognized = get_error_embed(e, self.locale)
        if not recognized:
            self.bot.capture_exception(e)
        if await self._send(Alert(LocaleStr(key="planet_alert_login_error"), embed, {})):
            await self._update_alerts(login_reminder=False)


class PlanetAlertNotify:
    _lock: ClassVar[asyncio.Lock] = asyncio.Lock()

    @classmethod
    async def execute(cls, bot: HoyoBuddy) -> None:
        if cls._lock.locked():
            return

        async with cls._lock:
            # An unhandled exception permanently stops the tasks.loop
            try:
                all_alerts = await PlanetAlerts.all().prefetch_related("account__user__settings")
                semaphore = asyncio.Semaphore(MAX_CONCURRENT_ACCOUNTS)
                await asyncio.gather(*(cls._check(bot, alerts, semaphore) for alerts in all_alerts))
            except Exception as e:
                bot.capture_exception(e)

    @classmethod
    async def _check(
        cls, bot: HoyoBuddy, alerts: PlanetAlerts, semaphore: asyncio.Semaphore
    ) -> None:
        async with semaphore:
            try:
                await AlertChecker(bot, alerts).run()
            except Exception as e:
                bot.capture_exception(e)
