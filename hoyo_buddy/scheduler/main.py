from __future__ import annotations

import asyncio
import datetime
from typing import TYPE_CHECKING, Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from loguru import logger

from hoyo_buddy.config import CONFIG
from hoyo_buddy.db.models.hoyo_account import HoyoAccount
from hoyo_buddy.hoyo.auto_tasks.accompany_checkin import AccompanyCheckin
from hoyo_buddy.hoyo.auto_tasks.auto_gacha_import import AutoGachaImport
from hoyo_buddy.hoyo.auto_tasks.auto_mimo import AutoMimoBuy, AutoMimoDraw, AutoMimoTask
from hoyo_buddy.hoyo.auto_tasks.auto_redeem import AutoRedeem
from hoyo_buddy.hoyo.auto_tasks.daily_checkin import DailyCheckin
from hoyo_buddy.hoyo.auto_tasks.mimo_snipe import MimoRestockSnipe
from hoyo_buddy.hoyo.auto_tasks.mixin import AutoTaskQueue
from hoyo_buddy.hoyo.auto_tasks.planet_market import PlanetMarketCollect
from hoyo_buddy.hoyo.auto_tasks.update_standard_items import UpdateStandardItems
from hoyo_buddy.utils import get_now

if TYPE_CHECKING:
    from collections.abc import Coroutine

    import aiohttp
    import asyncpg

INTERVAL_MIN = 10
# Must stay below pm2's kill_timeout for hb-scheduler in pm2.json. Gacha imports and accompany
# reads can take a while per account
DRAIN_TIMEOUT = 180


class Scheduler:
    def __init__(self, session: aiohttp.ClientSession, pool: asyncpg.Pool) -> None:
        self.scheduler = AsyncIOScheduler(timezone="UTC")
        self.session = session
        self.pool = pool
        self._auto_tasks: set[asyncio.Task] = set()

    @staticmethod
    async def reset_mimo_all_claimed_time() -> None:
        utc_now = get_now(datetime.UTC)
        await (
            HoyoAccount.filter(mimo_all_claimed_time__isnull=False)
            .exclude(mimo_all_claimed_time__day=utc_now.day)
            .update(mimo_all_claimed_time=None)
        )

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro)
        self._auto_tasks.add(task)
        task.add_done_callback(self._auto_tasks.discard)

    async def run_auto_tasks(self) -> None:
        # Mimo
        await self.reset_mimo_all_claimed_time()
        self._spawn(AutoMimoTask.execute())
        self._spawn(AutoMimoBuy.execute())
        self._spawn(AutoMimoDraw.execute())

        # Redeem
        self._spawn(AutoRedeem.execute(self.session))

        # Check-in
        self._spawn(DailyCheckin.execute())

        # Character accompany
        self._spawn(AccompanyCheckin.execute())

        # Gacha import
        self._spawn(AutoGachaImport.execute(self.session, self.pool))

        # Petit Planet markets
        self._spawn(PlanetMarketCollect.execute())

    async def send_heartbeat(self) -> None:
        if CONFIG.scheduler_heartbeat_url is None:
            logger.warning("Scheduler heartbeat URL is not set in the configuration.")
            return

        await self.session.get(CONFIG.scheduler_heartbeat_url)

    def start(self) -> None:
        self.scheduler.add_job(
            self.run_auto_tasks,
            "interval",
            minutes=INTERVAL_MIN,
            id="auto_tasks",
            next_run_time=get_now(datetime.UTC),
        )
        self.scheduler.add_job(
            MimoRestockSnipe.schedule,
            "interval",
            hours=1,
            id="mimo_restock_snipe",
            args=[self.scheduler],
            next_run_time=get_now(datetime.UTC),
        )
        self.scheduler.add_job(
            UpdateStandardItems.execute,
            "interval",
            hours=24,
            id="update_standard_items",
            args=[self.session],
            next_run_time=get_now(datetime.UTC),
        )
        if CONFIG.scheduler_heartbeat_url is not None:
            self.scheduler.add_job(
                self.send_heartbeat,
                "interval",
                minutes=1,
                id="heartbeat",
                next_run_time=get_now(datetime.UTC),
            )
        self.scheduler.start()

    async def shutdown(self) -> None:
        """Let the accounts being processed and any running snipe finish, so no account is cut
        off between the game action and saving its last run time.
        """
        # The heartbeat keeps running so the drain doesn't look like an outage
        for job in self.scheduler.get_jobs():
            if job.id != "heartbeat":
                job.pause()
        AutoTaskQueue.stop_all()

        running = self._auto_tasks | MimoRestockSnipe.running
        if running:
            logger.info(f"Waiting up to {DRAIN_TIMEOUT}s for {len(running)} running tasks")
            _, pending = await asyncio.wait(running, timeout=DRAIN_TIMEOUT)
            if pending:
                logger.warning(f"{len(pending)} tasks did not finish in time, cancelling them")
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)

        # APScheduler cancels running coroutine jobs here, so this has to come after the wait
        self.scheduler.shutdown(wait=False)
