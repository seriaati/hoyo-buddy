from __future__ import annotations

import asyncio
import datetime
from collections import defaultdict
from typing import TYPE_CHECKING, ClassVar

from loguru import logger
from tortoise.expressions import Q

from hoyo_buddy.bot.error_handler import get_error_embed
from hoyo_buddy.constants import CONCURRENT_TASK_NUM, MAX_PROXY_ERROR_NUM, PLANET_MATCH_LOCALE
from hoyo_buddy.db.models import HoyoAccount, PlanetCropPrice, PlanetShopStock
from hoyo_buddy.enums import Game, Locale
from hoyo_buddy.hoyo.auto_tasks.mixin import AutoTaskQueue
from hoyo_buddy.utils import capture_exception, error_handler, get_now, sleep

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hoyo_buddy.hoyo.clients.gpy import PlanetMarket

MISSING_PRICE_RETRY_INTERVAL = datetime.timedelta(hours=1)
FAILURE_RETRY_INTERVAL = datetime.timedelta(hours=6)


class PlanetMarketCollect:
    _lock: ClassVar[asyncio.Lock] = asyncio.Lock()
    _count: ClassVar[int]
    _error_counts: ClassVar[defaultdict[int, int]]

    @classmethod
    async def execute(cls) -> None:
        if cls._lock.locked():
            logger.debug(f"{cls.__name__} is already running")
            return

        async with cls._lock:
            start = asyncio.get_event_loop().time()

            try:
                cls._count = 0
                cls._error_counts = defaultdict(int)

                for model in (PlanetCropPrice, PlanetShopStock):
                    await model.filter(expires_at__lte=get_now()).delete()

                accounts = await cls._get_due_accounts()
                if not accounts:
                    logger.debug(f"Queue is empty for {cls.__name__}")
                    return

                queue = AutoTaskQueue()
                for account in accounts:
                    queue.put_nowait(account)

                logger.info(f"Starting {cls.__name__} for {queue.qsize()} accounts")
                tasks = [
                    asyncio.create_task(cls._collect_task(queue))
                    for _ in range(min(CONCURRENT_TASK_NUM, len(accounts)))
                ]

                await queue.join()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            except Exception as e:
                capture_exception(e)
            else:
                logger.info(f"{cls.__name__} finished, count={cls._count}")
                logger.info(
                    f"{cls.__name__} took {asyncio.get_event_loop().time() - start:.2f} seconds"
                )

    @staticmethod
    async def _get_due_accounts() -> Sequence[HoyoAccount]:
        return await HoyoAccount.filter(
            Q(next_market_time__isnull=True) | Q(next_market_time__lte=get_now()),
            game=Game.PETIT_PLANET,
            collect_market=True,
        )

    @classmethod
    async def _collect_task(cls, queue: asyncio.Queue[HoyoAccount]) -> None:
        while True:
            account = await queue.get()
            logger.debug(f"{cls.__name__} is processing account {account}")

            try:
                await cls._collect(account)
            except Exception as e:
                with error_handler():
                    await cls._handle_error(e, account, queue)
            else:
                cls._count += 1
            finally:
                await sleep("planet_market")
                queue.task_done()

    @classmethod
    async def _collect(cls, account: HoyoAccount) -> None:
        client = account.client
        client.use_proxy = True
        client.set_lang(PLANET_MATCH_LOCALE)

        market = await client.get_planet_market(account.uid)
        await PlanetCropPrice.record(account, market)
        await PlanetShopStock.record(account, market)
        await HoyoAccount.filter(id=account.id).update(next_market_time=cls._get_next_time(market))

    @staticmethod
    def _get_next_time(market: PlanetMarket) -> datetime.datetime:
        refresh_time = min(market.crop_countdown.refresh_time, market.goods_countdown.refresh_time)
        if all(crop.price for crop in market.crops):
            return refresh_time
        # The API has no prices for a while after some refreshes
        return min(refresh_time, get_now() + MISSING_PRICE_RETRY_INTERVAL)

    @classmethod
    async def _handle_error(
        cls, e: Exception, account: HoyoAccount, queue: asyncio.Queue[HoyoAccount]
    ) -> None:
        _, recognized = get_error_embed(e, Locale.american_english)
        cls._error_counts[account.id] += 1
        if not recognized and cls._error_counts[account.id] < MAX_PROXY_ERROR_NUM:
            await queue.put(account)
            return

        # Users didn't ask for this task, so failures are not sent to them
        capture_exception(e)
        await HoyoAccount.filter(id=account.id).update(
            next_market_time=get_now() + FAILURE_RETRY_INTERVAL
        )
