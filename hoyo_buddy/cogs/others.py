from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.app_commands import locale_str
from discord.ext import commands, tasks
from loguru import logger

from hoyo_buddy.commands.configs import COMMANDS
from hoyo_buddy.config import CONFIG
from hoyo_buddy.constants import INSTALL_URL, get_docs_url
from hoyo_buddy.db import Settings as UserSettings
from hoyo_buddy.db import get_dyk
from hoyo_buddy.db.models.hoyo_account import HoyoAccount
from hoyo_buddy.db.utils import get_locale
from hoyo_buddy.ui.sponsor import get_sponsor_perks_message

from ..embeds import DefaultEmbed
from ..emojis import DISCORD_WHITE_ICON, GITHUB_WHITE_ICON
from ..l10n import LocaleStr
from ..types import Interaction
from ..ui import Button, View
from ..utils import get_discord_user_md_link

if TYPE_CHECKING:
    from ..bot import HoyoBuddy

ABOUT_ROLES = (
    (1378911459366666260, "about_command.team_members"),
    (1266651937411960882, "about_command.designers"),
    (1010181916642787503, "about_command.translators"),
    (1459757805442568263, "about_command.guide_writers"),
    (1452445065929560115, "about_command.contributors"),
    (1117992633827082251, "about_command.sponsors"),
)
ABOUT_ROLE_MEMBERS_KEY = "about_role_members"
ABOUT_ROLE_MEMBERS_TTL = 3600


class Others(commands.Cog):
    def __init__(self, bot: HoyoBuddy) -> None:
        self.bot = bot
        self.repo_url = "https://github.com/seriaati/hoyo-buddy"

    async def cog_load(self) -> None:
        if CONFIG.is_dev:
            return
        self.update_stat_vcs.start()

    def cog_unload(self) -> None:
        if CONFIG.is_dev:
            return
        self.update_stat_vcs.cancel()

    @tasks.loop(hours=2)
    async def update_stat_vcs(self) -> None:
        guild = await self.bot.get_or_fetch_guild()
        if guild is None:
            logger.warning("Skipping update_stat_vcs: guild not found")
            return

        category_id = 1309451146556997683
        category = discord.utils.get(guild.categories, id=category_id)
        if category is None:
            return

        vc_ids = [vc.id for vc in category.voice_channels]
        vc_rotator = itertools.cycle(vc_ids)

        # Server installs
        server_count = len(self.bot.guilds)
        vc = guild.get_channel(next(vc_rotator))
        if vc is not None:
            await vc.edit(name=f"{server_count} Servers")

        # User installs
        app_info = await self.bot.application_info()
        user_count = app_info.approximate_user_install_count
        vc = guild.get_channel(next(vc_rotator))
        if vc is not None:
            await vc.edit(name=f"{user_count} User Installs")

        # Accounts
        account_count = await HoyoAccount.all().count()
        vc = guild.get_channel(next(vc_rotator))
        if vc is not None:
            await vc.edit(name=f"{account_count} Accounts")

    @update_stat_vcs.before_loop
    async def before_update_stat_vcs(self) -> None:
        await self.bot.wait_until_ready()

    async def _get_role_member_links(self, guild: discord.Guild) -> dict[str, list[str]]:
        cached: dict[str, list[str]] | None = await self.bot.cache.get(ABOUT_ROLE_MEMBERS_KEY)
        if cached is not None:
            return cached

        # Fetched over REST because interactions workers have no member cache to chunk
        links: dict[str, list[str]] = {str(role_id): [] for role_id, _ in ABOUT_ROLES}
        async for member in guild.fetch_members(limit=None):
            for role_id, _ in ABOUT_ROLES:
                if member.get_role(role_id) is not None:
                    links[str(role_id)].append(get_discord_user_md_link(member))

        await self.bot.cache.set(ABOUT_ROLE_MEMBERS_KEY, links, ttl=ABOUT_ROLE_MEMBERS_TTL)
        return links

    @staticmethod
    def _add_role_members_field(embed: DefaultEmbed, links: list[str], *, key: str) -> None:
        value = ""
        for link in links:
            if len(value) + len(link) + 1 > 1024:
                break
            value = f"{value} {link}".strip()

        if value:
            embed.add_field(name=LocaleStr(key=key), value=value, inline=False)

    @app_commands.command(name=locale_str("about"), description=COMMANDS["about"].description)
    async def about_command(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=True)

        guild = await self.bot.get_or_fetch_guild()
        if guild is None:
            msg = "This command can only be used in a server."
            raise ValueError(msg)

        await UserSettings.get(user_id=i.user.id)
        locale = await get_locale(i)
        embed = DefaultEmbed(
            locale=locale,
            title=f"{self.bot.user.name if self.bot.user is not None else 'Hoyo Buddy'} {self.bot.version}",
            description=LocaleStr(key="about_embed.description"),
        )

        role_member_links = await self._get_role_member_links(guild)
        for role_id, key in ABOUT_ROLES:
            self._add_role_members_field(embed, role_member_links[str(role_id)], key=key)

        # guild count
        embed.add_field(
            name=LocaleStr(key="about_command.guild_count"),
            value=str(self.bot.application.approximate_guild_count if self.bot.application else 0),
        )

        # ram usage
        embed.add_field(
            name=LocaleStr(key="about_command.ram_usage"), value=f"{self.bot.ram_usage:.2f} MB"
        )

        # uptime
        uptime = discord.utils.format_dt(i.client.uptime, "R")
        embed.add_field(name=LocaleStr(key="about_command.uptime"), value=uptime)

        # url buttons
        view = View(locale=locale, author=None)
        view.add_item(Button(label="GitHub", url=self.repo_url, emoji=GITHUB_WHITE_ICON, row=0))
        view.add_item(
            Button(
                label=LocaleStr(key="about_command.discord_server"),
                url="https://link.seria.moe/hb-dc",
                emoji=DISCORD_WHITE_ICON,
                row=0,
            )
        )
        view.add_item(
            Button(label=LocaleStr(key="about_command.website"), url="https://hb.seria.moe", row=1)
        )
        view.add_item(
            Button(
                label=LocaleStr(key="about_command.support"),
                url="https://link.seria.moe/donate",
                row=1,
            )
        )
        view.add_item(
            Button(
                label=LocaleStr(key="about_command.contribute"),
                url="https://github.com/seriaati/hoyo-buddy/blob/main/CONTRIBUTING.md",
                row=1,
            )
        )
        view.add_item(
            Button(
                label=LocaleStr(key="changelog_embed_title"),
                url=get_docs_url("release-notes", locale=locale),
                row=1,
            )
        )
        view.add_item(
            Button(
                label=LocaleStr(key="status_page_btn_label"),
                url="https://status.seria.moe/?category=Hoyo%20Buddy",
                row=2,
            )
        )
        view.add_item(
            Button(
                label=LocaleStr(key="docs_page_btn_label"),
                url=get_docs_url("intro", locale=locale),
                row=2,
            )
        )
        view.add_item(Button(label=LocaleStr(key="invite_page_btn_label"), url=INSTALL_URL, row=2))

        # brand image
        image_ = discord.File(
            "hoyo-buddy-assets/assets/brand/LIGHT-en_US.png", filename="brand.png"
        )
        embed.set_image(image_)

        view.message = await i.edit_original_response(
            embed=embed, attachments=[image_], view=view, content=await get_dyk(i)
        )

    @app_commands.command(
        name=app_commands.locale_str("invite"), description=COMMANDS["invite"].description
    )
    async def invite_command(self, i: Interaction) -> None:
        await i.response.send_message(INSTALL_URL, ephemeral=True)

    @app_commands.command(
        name=app_commands.locale_str("help"), description=COMMANDS["help"].description
    )
    async def help_command(self, i: Interaction) -> None:
        locale = await get_locale(i)
        content = LocaleStr(
            custom_str="- [{server_label}](https://discord.gg/ryfamUykRw)\n- [{docs_label}](<{docs_url}>)\n - [{status_label}]({status_url})",
            server_label=LocaleStr(key="about_command.discord_server"),
            docs_label=LocaleStr(key="docs_page_btn_label"),
            docs_url=get_docs_url("intro", locale=locale),
            status_label=LocaleStr(key="status_page_btn_label"),
            status_url="https://status.seria.moe/?category=Hoyo%20Buddy",
        )
        await i.response.send_message(content.translate(locale), ephemeral=True)

    @app_commands.command(
        name=app_commands.locale_str("sponsor"), description=COMMANDS["sponsor"].description
    )
    async def sponsor_command(self, i: Interaction) -> None:
        locale = await get_locale(i)
        embed, view = await get_sponsor_perks_message(i.user.id, locale)
        await i.response.send_message(embed=embed, view=view, ephemeral=True)


async def setup(bot: HoyoBuddy) -> None:
    await bot.add_cog(Others(bot))
