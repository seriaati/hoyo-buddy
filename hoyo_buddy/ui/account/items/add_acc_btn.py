from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import ButtonStyle

from hoyo_buddy.api.schemas import Params
from hoyo_buddy.constants import FREE_ACCOUNT_LIMIT, FRONTEND_URLS
from hoyo_buddy.db import HoyoAccount, is_supporter
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.emojis import ADD
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui import Button
from hoyo_buddy.ui.sponsor import SponsorPerksView

if TYPE_CHECKING:
    from hoyo_buddy.types import Interaction

    from ..view import AccountManager
else:
    AccountManager = None


async def is_at_account_limit(user_id: int) -> bool:
    if await is_supporter(user_id):
        return False
    return await HoyoAccount.filter(user_id=user_id).count() >= FREE_ACCOUNT_LIMIT


class AddAccountButton(Button[AccountManager]):
    def __init__(self) -> None:
        super().__init__(
            custom_id="add_account",
            emoji=ADD,
            label=LocaleStr(key="add_account_button_label"),
            style=ButtonStyle.primary,
        )

    async def callback(self, i: Interaction) -> None:
        view = self.view
        locale = view.locale
        params = Params(
            locale=locale.value,
            user_id=i.user.id,
            channel_id=i.channel.id if i.channel is not None else None,
            guild_id=i.guild.id if i.guild is not None else None,
        )
        login_url = FRONTEND_URLS[i.client.env] + f"/platforms?{params.to_query_string()}"

        if await is_at_account_limit(i.user.id):
            embed = DefaultEmbed(
                locale,
                title=LocaleStr(key="account_limit_error_title"),
                description=LocaleStr(key="account_limit_error_message", limit=FREE_ACCOUNT_LIMIT),
            )
            # Free users at the limit still need the login flow to refresh cookies of accounts
            # they already have, the API only rejects new accounts.
            limit_view = SponsorPerksView(locale)
            limit_view.add_item(
                discord.ui.Button(
                    label=LocaleStr(key="account_relogin_button_label").translate(locale),
                    url=login_url,
                )
            )
            await i.response.edit_message(embed=embed, view=limit_view)
            return

        embed = DefaultEmbed(
            locale,
            title=LocaleStr(key="add_account_button_label"),
            description=LocaleStr(key="account_add_start_message"),
        )
        view.clear_items()
        view.add_item(Button(label=LocaleStr(key="hbls_button_label"), url=login_url))
        await i.response.edit_message(embed=embed, view=view)
