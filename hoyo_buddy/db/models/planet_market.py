# pyright: reportAssignmentType=false
from __future__ import annotations

import random
from typing import TYPE_CHECKING, Any, NamedTuple, Self

from tortoise import fields
from tortoise.contrib.postgres.functions import Random
from tortoise.expressions import Q
from tortoise.functions import Count, Max, Sum
from tortoise.transactions import in_transaction

from hoyo_buddy.utils import get_now

from .base import BaseModel
from .hoyo_account import HoyoAccount

if TYPE_CHECKING:
    import datetime
    from collections.abc import Sequence

    from tortoise.queryset import QuerySet

    from hoyo_buddy.hoyo.clients.gpy import PlanetMarket


OFFER_POOL_SIZE = 15


class PlanetOffer(NamedTuple):
    price: int
    star_code: str
    expires_at: datetime.datetime


class CropStats(NamedTuple):
    best: int | None
    """Highest price among other players who share their Star Code."""
    average: float
    players: int


class PlanetMarketEntry(BaseModel):
    """Something on the market of an account's planet, replaced every time it's collected."""

    id = fields.IntField(pk=True, generated=True)
    account: fields.ForeignKeyRelation[HoyoAccount] = fields.ForeignKeyField(
        "models.HoyoAccount", related_name=False
    )
    server = fields.CharField(max_length=32)
    """Server ID from the API, unlike `HoyoAccount.server` which is a display name."""
    price = fields.IntField()
    star_code = fields.CharField(max_length=32)
    """Stored for every account, but must only be shown if the account shares it."""
    expires_at = fields.DatetimeField(index=True)

    account_id: int

    class Meta:
        abstract = True

    @staticmethod
    def _get_shared_fields(account: HoyoAccount, market: PlanetMarket) -> dict[str, Any]:
        return {
            "account_id": account.id,
            "server": market.player.server,
            "star_code": market.star_code.code if market.star_code.available else "",
        }

    @classmethod
    async def _replace(cls, account: HoyoAccount, entries: Sequence[Self]) -> None:
        async with in_transaction():
            # The scheduler and the market command can save the same account at the same time
            await HoyoAccount.filter(id=account.id).select_for_update().first()
            await cls.filter(account_id=account.id).delete()
            await cls.bulk_create(entries)

    @classmethod
    def _current(cls, server: str) -> QuerySet[Self]:
        return cls.filter(expires_at__gt=get_now(), server=server, account__collect_market=True)

    @staticmethod
    def _visitable_by(account: HoyoAccount) -> Q:
        # Compares UIDs because the same game account can be linked by multiple users
        return Q(account__share_star_code=True) & ~Q(star_code="") & ~Q(account__uid=account.uid)

    @classmethod
    async def get_own(cls, account: HoyoAccount) -> list[Self]:
        return await cls.filter(
            account_id=account.id, expires_at__gt=get_now(), account__collect_market=True
        )

    @classmethod
    async def get_offers(
        cls, account: HoyoAccount, server: str, *, amount: int, **filters: Any
    ) -> list[PlanetOffer]:
        """Get random planets among the best paying ones, so visitors don't all go to the same one."""
        rows = (
            await cls._current(server)
            .filter(cls._visitable_by(account), **filters)
            .annotate(random=Random())
            .order_by("-price", "random")
            .limit(OFFER_POOL_SIZE)
            .values_list("price", "star_code", "expires_at")
        )
        pool = list({row[1]: PlanetOffer(*row) for row in rows}.values())
        offers = random.sample(pool, min(amount, len(pool)))
        return sorted(offers, key=lambda offer: offer.price, reverse=True)


class PlanetCropPrice(PlanetMarketEntry):
    item_id = fields.IntField()
    period_ends_at = fields.DatetimeField()
    """When the crops that can be sold change."""

    class Meta:
        unique_together = ("account", "item_id")

    @classmethod
    async def record(cls, account: HoyoAccount, market: PlanetMarket) -> None:
        prices = [
            cls(
                **cls._get_shared_fields(account, market),
                item_id=crop.id,
                price=crop.price,
                expires_at=market.crop_countdown.refresh_time,
                period_ends_at=market.weekly_countdown.refresh_time,
            )
            for crop in market.crops
            if crop.price
        ]
        await cls._replace(account, prices)

    @classmethod
    async def get_stats(cls, account: HoyoAccount, server: str) -> dict[int, CropStats]:
        """Get price statistics of each crop on the server, keyed by item ID."""
        rows = (
            await cls._current(server)
            .annotate(
                best=Max("price", _filter=cls._visitable_by(account)),
                total=Sum("price"),
                players=Count("id"),
            )
            .group_by("item_id")
            .values("item_id", "best", "total", "players")
        )
        return {
            row["item_id"]: CropStats(row["best"], row["total"] / row["players"], row["players"])
            for row in rows
        }


class PlanetShopStock(PlanetMarketEntry):
    # The API uses different IDs for the same item in shops and in search results, so items are
    # matched by name, which has to be in the same language for everyone
    name = fields.CharField(max_length=128, index=True)

    class Meta:
        unique_together = ("account", "name")

    @classmethod
    async def record(cls, account: HoyoAccount, market: PlanetMarket) -> None:
        """Save the account's shop stock, `market` must be in the language of `PLANET_MATCH_LOCALE`."""
        stock = {
            item.name: cls(
                **cls._get_shared_fields(account, market),
                name=item.name,
                price=item.price,
                expires_at=market.goods_countdown.refresh_time,
            )
            for item in market.goods
        }
        await cls._replace(account, list(stock.values()))


class PlanetAlerts(BaseModel):
    account: fields.OneToOneRelation[HoyoAccount] = fields.OneToOneField(
        "models.HoyoAccount", related_name="planet_alerts", pk=True
    )

    login_reminder = fields.BooleanField(default=False)
    login_reminder_hours = fields.SmallIntField(default=3)
    """How long before the daily reset to remind the user."""
    next_login_check: fields.Field[datetime.datetime | None] = fields.DatetimeField(null=True)
    login_check_failures = fields.SmallIntField(default=0)

    wishlist_enabled = fields.BooleanField(default=True)
    wishlist: fields.Field[list[dict[str, str]]] = fields.JSONField(default=list)
    """Shop items as {"name": str, "match_name": str}, see `PlanetShopStock.name`."""

    crops_enabled = fields.BooleanField(default=True)
    crop_targets: fields.Field[dict[str, dict[str, Any]]] = fields.JSONField(default=dict)
    """Crops as {"name": str, "price": int}, keyed by item ID."""
    crop_period_reminder = fields.BooleanField(default=False)

    notified: fields.Field[dict[str, str]] = fields.JSONField(default=dict)
    """Alerts that were already sent, with the ISO time until when they shouldn't be repeated."""

    account_id: int
