from __future__ import annotations

import asyncio
import datetime
from typing import TYPE_CHECKING, Any

from discord import ui
from discord.ext import commands, tasks
from loguru import logger

from hoyo_buddy.db.models.json_file import JSONFile
from hoyo_buddy.hoyo.auto_tasks.auto_mimo import AutoMimoBuy, AutoMimoDraw, AutoMimoTask
from hoyo_buddy.hoyo.auto_tasks.embed_sender import EmbedSender
from hoyo_buddy.hoyo.auto_tasks.web_events_notify import WebEventsNotify

from ..config import CONFIG
from ..constants import GI_UID_PREFIXES, UTC_8
from ..hoyo.auto_tasks.auto_redeem import AutoRedeem
from ..hoyo.auto_tasks.daily_checkin import DailyCheckin
from ..hoyo.auto_tasks.farm_check import FarmChecker
from ..hoyo.auto_tasks.notes_check import NotesChecker
from ..hoyo.auto_tasks.planet_alerts import PlanetAlertNotify
from ..utils import get_now

if TYPE_CHECKING:
    from hoyo_buddy.types import Interaction

    from ..bot import HoyoBuddy


class RunTaskButton(ui.Button):
    def __init__(self, task_cls: Any) -> None:
        super().__init__(label=task_cls.__name__, custom_id=f"run_task:{task_cls.__name__}")
        self.task_cls = task_cls

    async def callback(self, i: Interaction) -> None:
        await i.response.send_message(f"{self.task_cls.__name__} task started")
        asyncio.create_task(self.task_cls.execute(i.client))


# Persistent (no timeout, fixed custom IDs, registered in cog_load), so it survives restarts
# without a session: it has no state.
class RunTaskView(ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        tasks = (
            DailyCheckin,
            NotesChecker,
            AutoRedeem,
            AutoMimoTask,
            AutoMimoBuy,
            AutoMimoDraw,
            WebEventsNotify,
            EmbedSender,
            PlanetAlertNotify,
        )
        for task in tasks:
            self.add_item(RunTaskButton(task))

    async def interaction_check(self, i: Interaction) -> bool:
        return await i.client.is_owner(i.user)

    @ui.button(label="FarmChecker", custom_id="run_task:FarmChecker")
    async def farm_check(self, i: Interaction, _: ui.Button) -> None:
        await i.response.send_message("FarmChecker task started")
        for uid_start in GI_UID_PREFIXES:
            asyncio.create_task(FarmChecker(i.client).execute(uid_start))


class Schedule(commands.Cog):
    def __init__(self, bot: HoyoBuddy) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(RunTaskView())
        if not self.bot.config.schedule:
            return

        self.run_send_embeds.start()
        self.run_farm_checks.start()
        self.run_notes_check.start()
        self.run_web_events_notify.start()
        self.run_planet_alerts.start()
        self.update_supporter_ids.start()

        self.update_assets.start()

    async def cog_unload(self) -> None:
        self.run_send_embeds.cancel()
        self.run_farm_checks.cancel()
        self.run_notes_check.cancel()
        self.run_web_events_notify.cancel()
        self.run_planet_alerts.cancel()
        self.update_supporter_ids.cancel()

        self.update_assets.cancel()

    async def cog_check(self, ctx: commands.Context) -> bool:
        return await self.bot.is_owner(ctx.author)

    @commands.command(name="run-task", aliases=["rt"])
    async def run_task(self, ctx: commands.Context) -> None:
        await ctx.send("Select a task to run", view=RunTaskView())

    @tasks.loop(time=[datetime.time(hour, 0, 0, tzinfo=UTC_8) for hour in (4, 11, 17)])
    async def run_farm_checks(self) -> None:
        self.bot.farm_check_running = True
        hour = get_now().hour

        if hour == 11:
            await FarmChecker(self.bot).execute("7")
        elif hour == 17:
            await FarmChecker(self.bot).execute("6")
        else:
            for uid_start in GI_UID_PREFIXES:
                if uid_start in {"7", "6"}:
                    continue
                await FarmChecker(self.bot).execute(uid_start)

        self.bot.farm_check_running = False

    @tasks.loop(time=datetime.time(11, 0, 0, tzinfo=UTC_8))
    async def update_assets(self) -> None:
        await self.bot.update_assets()

    @tasks.loop(minutes=1)
    async def run_notes_check(self) -> None:
        await NotesChecker.execute(self.bot)

    @tasks.loop(minutes=1)
    async def run_send_embeds(self) -> None:
        await EmbedSender.execute(self.bot)

    @tasks.loop(time=[datetime.time(hour, 0, 0, tzinfo=UTC_8) for hour in range(0, 24, 1)])
    async def run_web_events_notify(self) -> None:
        await WebEventsNotify.execute(self.bot)

    @tasks.loop(minutes=10)
    async def run_planet_alerts(self) -> None:
        await PlanetAlertNotify.execute(self.bot)

    @tasks.loop(minutes=10)
    async def update_supporter_ids(self) -> None:
        api_key = CONFIG.sponsors_api_key
        if api_key is None:
            logger.warning("Sponsors API key is not set, skipping supporter ID update.")
            return

        try:
            async with self.bot.session.get(
                "https://api.seria.moe/sponsors", headers={"x-api-key": api_key}
            ) as resp:
                resp.raise_for_status()
                sponsors: list[dict[str, Any]] = await resp.json()
            supporter_ids = [int(sponsor["id"]) for sponsor in sponsors]
        except Exception as e:
            logger.error(f"Failed to update supporter IDs from sponsors API: {e}")
            self.bot.capture_exception(e)
            return

        await JSONFile.write("supporter_ids.json", supporter_ids)

    @commands.command(name="update-supporter-ids", aliases=["usi"])
    async def update_supporter_ids_command(self, ctx: commands.Context) -> None:
        """Update the supporter IDs from the sponsors API."""
        message = await ctx.send("Updating supporter IDs...")
        await self.update_supporter_ids()
        await message.edit(content="Supporter IDs updated.")

    @run_farm_checks.before_loop
    @update_assets.before_loop
    @run_notes_check.before_loop
    @run_send_embeds.before_loop
    @run_web_events_notify.before_loop
    @run_planet_alerts.before_loop
    @update_supporter_ids.before_loop
    async def before_loops(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: HoyoBuddy) -> None:
    await bot.add_cog(Schedule(bot))
