from __future__ import annotations

from itertools import starmap
from typing import TYPE_CHECKING, Any

import discord
import genshin
from genshin import Game

from hoyo_buddy import emojis, ui
from hoyo_buddy.db import User, draw_locale, get_dyk
from hoyo_buddy.draw.main_funcs import draw_checkin_card
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.enums import Platform
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.models import DrawInput, Reward
from hoyo_buddy.ui import Button
from hoyo_buddy.ui.settings.button import FakeSettingsButton
from hoyo_buddy.utils import ephemeral, get_now

if TYPE_CHECKING:
    import asyncio
    import concurrent.futures
    import io

    import aiohttp
    from genshin.models import DailyRewardInfo

    from hoyo_buddy.db import HoyoAccount
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction

CHECK_IN_URLS = {
    Game.GENSHIN: "https://act.hoyolab.com/ys/event/signin-sea-v3/index.html?act_id=e202102251931481",
    Game.HONKAI: "https://act.hoyolab.com/bbs/event/signin-bh3/index.html?act_id=e202110291205111",
    Game.STARRAIL: "https://act.hoyolab.com/bbs/event/signin/hkrpg/index.html?act_id=e202303301540311",
    Game.ZZZ: "https://act.hoyolab.com/bbs/event/signin/zzz/e202406031448091.html?act_id=e202406031448091",
    Game.TOT: "https://act.hoyolab.com/bbs/event/signin/nxx/index.html?act_id=e202202281857121",
    Game.PETIT_PLANET: "https://act.hoyolab.com/planet/mx-community/signin/index.html?hyl_presentation_style=fullscreen&hyl_auth_required=true#/pages/index?act_id=e202611201450041&biz=planet",
}


class CheckInUI(ui.LayoutView):
    def __init__(
        self,
        account: HoyoAccount,
        dark_mode: bool,
        *,
        author: discord.User | discord.Member,
        locale: Locale,
    ) -> None:
        super().__init__(author=author, locale=locale)
        self.account = account
        self.client = account.client
        self.client.set_lang(locale)

        self.dark_mode = dark_mode
        self._bytes_obj: io.BytesIO | None = None
        self._rows: list[list[Button[CheckInUI]]] = [[]]
        self.dyk = ""
        self.add_items()

    def add_items(self) -> None:
        self._rows[0].append(CheckInButton())
        if self.client.game is not None and self.account.platform is Platform.HOYOLAB:
            if self.client.game not in CHECK_IN_URLS:
                msg = f"Check-in URL for {self.client.game} is not available."
                raise ValueError(msg)
            self._rows[0].append(
                Button(
                    url=CHECK_IN_URLS[self.client.game],
                    label=LocaleStr(key="make_up_for_checkin_button_label"),
                )
            )
        self._rows.append([FakeSettingsButton()])

    def render(self, embed: discord.Embed) -> None:
        self.clear_items()
        self.add_item(ui.EmbedContainer(embed, *starmap(ui.ActionRow, self._rows)))
        if self.dyk:
            self.add_item(ui.TextDisplay(self.dyk))

    async def _get_rewards(self) -> tuple[list[Reward], DailyRewardInfo]:
        client = self.client

        monthly_rewards = await client.get_monthly_rewards()
        monthly_rewards = [
            Reward(name=r.name, amount=r.amount, index=i, claimed=False, icon=r.icon)
            for i, r in enumerate(monthly_rewards, 1)
        ]

        claimed_rewards = await client.claimed_rewards(limit=get_now().day)
        claimed_rewards = claimed_rewards[::-1]
        claimed_rewards = [r for r in claimed_rewards if r.time.month == get_now().month]

        reward_info = await client.get_reward_info()
        this_month_claim_num = reward_info.claimed_rewards

        for r in monthly_rewards[:this_month_claim_num]:
            r.claimed = True

        rewards_to_return = 3

        if this_month_claim_num < rewards_to_return:
            result = monthly_rewards[:rewards_to_return]
            next_reward = monthly_rewards[rewards_to_return]
        else:
            result = monthly_rewards[
                this_month_claim_num - rewards_to_return : this_month_claim_num
            ]

            try:
                next_reward = monthly_rewards[this_month_claim_num]
            except IndexError:
                next_reward = monthly_rewards[0]

        result.append(next_reward)
        return result, reward_info

    async def get_embed_and_image(
        self,
        session: aiohttp.ClientSession,
        executor: concurrent.futures.Executor,
        loop: asyncio.AbstractEventLoop,
    ) -> tuple[DefaultEmbed, io.BytesIO]:
        rewards, info = await self._get_rewards()

        bytes_obj = await draw_checkin_card(
            DrawInput(
                dark_mode=self.dark_mode,
                locale=draw_locale(self.locale, self.account),
                session=session,
                filename="check-in.webp",
                executor=executor,
                loop=loop,
            ),
            rewards,
        )

        embed = DefaultEmbed(
            self.locale,
            title=LocaleStr(key="daily_check_in"),
            description=LocaleStr(
                key="daily_checkin_embed_description",
                day=info.claimed_rewards,
                missed=info.missed_rewards,
            ),
        )
        embed.set_image(url="attachment://check-in.webp")
        embed.add_acc_info(self.account)
        return embed, bytes_obj

    async def start(self, i: Interaction) -> None:
        embed, self._bytes_obj = await self.get_embed_and_image(
            i.client.session, i.client.executor, i.client.loop
        )

        self._bytes_obj.seek(0)
        file_ = discord.File(self._bytes_obj, filename="check-in.webp")
        self.dyk = await get_dyk(i)
        self.render(embed)
        await i.followup.send(file=file_, view=self)
        self.message = await i.original_response()


class CheckInButton(Button[CheckInUI]):
    def __init__(self) -> None:
        super().__init__(
            style=discord.ButtonStyle.primary,
            label=LocaleStr(key="checkin_button_label"),
            emoji=emojis.FREE_CANCELLATION,
        )

    async def callback(self, i: Interaction) -> Any:
        client = self.view.client
        assert client.game is not None

        await i.response.defer(ephemeral=ephemeral(i))
        try:
            daily_reward = await client.claim_daily_reward()
        except genshin.DailyGeetestTriggered as e:
            await User.filter(id=i.user.id).update(
                temp_data={"geetest": e.gt, "challenge": e.challenge}
            )
            raise

        embed, self.view._bytes_obj = await self.view.get_embed_and_image(
            i.client.session, i.client.executor, i.client.loop
        )

        self.view._bytes_obj.seek(0)
        file_ = discord.File(self.view._bytes_obj, filename="check-in.webp")

        self.view.render(embed)
        await i.edit_original_response(attachments=[file_], view=self.view)
        embed = client.get_daily_reward_embed(daily_reward, self.view.locale, blur=True)
        await i.followup.send(embed=embed)
