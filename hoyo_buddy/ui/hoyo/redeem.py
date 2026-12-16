from __future__ import annotations

from typing import TYPE_CHECKING

from discord import ButtonStyle
from seria.utils import create_bullet_list

from hoyo_buddy.db import HoyoAccount, get_locale
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.emojis import GIFT_OUTLINE, LOADING, REDEEM_GIFT
from hoyo_buddy.enums import Game as GameEnum
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui import Button, ClassicSessionView, Label, Modal, SessionState, TextInput
from hoyo_buddy.ui.settings.account import can_auto_redeem
from hoyo_buddy.ui.settings.button import SettingsButton
from hoyo_buddy.ui.settings.view import SettingsCategory

if TYPE_CHECKING:
    import aiohttp
    from discord import Member, User
    from genshin import Game

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class GiftCodeModal(Modal):
    code_1: Label[TextInput] = Label(
        text=LocaleStr(key="gift_code_modal.code_input.label", num=1),
        component=TextInput(placeholder="https://hsr.hoyoverse.com/gift?code=..."),
    )
    code_2: Label[TextInput] = Label(
        text=LocaleStr(key="gift_code_modal.code_input.label", num=2),
        component=TextInput(placeholder="https://zzz.hoyoverse.com/gift?code=...", required=False),
    )
    code_3: Label[TextInput] = Label(
        text=LocaleStr(key="gift_code_modal.code_input.label", num=3),
        component=TextInput(placeholder="GENSHINGIFT", required=False),
    )
    code_4: Label[TextInput] = Label(
        text=LocaleStr(key="gift_code_modal.code_input.label", num=4),
        component=TextInput(placeholder="HSR2024", required=False),
    )
    code_5: Label[TextInput] = Label(
        text=LocaleStr(key="gift_code_modal.code_input.label", num=5),
        component=TextInput(placeholder="HOYOBUDDY", required=False),
    )


class RedeemState(SessionState):
    account_id: int
    available_codes: list[str]


class RedeemUI(ClassicSessionView[RedeemState]):
    kind = "redeem"
    state_model = RedeemState

    def __init__(
        self,
        account: HoyoAccount,
        available_codes: list[str],
        *,
        author: User | Member,
        locale: Locale,
        sid: str | None = None,
    ) -> None:
        state = RedeemState(
            author_id=author.id, account_id=account.id, available_codes=available_codes
        )
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.account = account
        self.account.client.set_lang(locale)
        self.available_codes = available_codes

        self._add_items()

    @classmethod
    async def restore(cls, sid: str, state: RedeemState, i: Interaction) -> RedeemUI | None:
        account = await HoyoAccount.get_or_none(id=state.account_id)
        if account is None:
            return None
        await HoyoAccount.load_show_uid(account)
        await account.fetch_related("notif_settings")
        return cls(
            account, state.available_codes, author=i.user, locale=await get_locale(i), sid=sid
        )

    @staticmethod
    async def fetch_available_codes(client: aiohttp.ClientSession, *, game: Game) -> list[str]:
        api_url = f"https://hoyo-codes.seria.moe/codes?game={game.value}"
        async with client.get(api_url) as resp:
            if resp.status != 200:
                return []
            data = await resp.json()
            return [code["code"] for code in data["codes"]]

    @property
    def start_embed(self) -> DefaultEmbed:
        embed = DefaultEmbed(
            self.locale,
            title=LocaleStr(key="redeem_codes_button.label"),
            description=LocaleStr(key="redeem_command_embed.description"),
        ).add_acc_info(self.account)

        if self.available_codes:
            embed.add_field(
                name=LocaleStr(key="redeem_cmd_available_codes"),
                value=create_bullet_list(self.available_codes),
            )
        return embed

    @property
    def cooldown_embed(self) -> DefaultEmbed:
        return DefaultEmbed(
            self.locale,
            title=LocaleStr(key="redeem_cooldown_embed.title"),
            description=LocaleStr(
                custom_str="{emoji} {desc}",
                emoji=LOADING,
                desc=LocaleStr(key="redeem_cooldown_embed.description"),
            ),
        ).add_acc_info(self.account)

    def _add_items(self) -> None:
        self.add_item(RedeemCodesButton())
        if self.account.game is not GameEnum.TOT:
            self.add_item(RedeemAllAvailableCodesButton())
        if can_auto_redeem(self.account):
            self.add_item(
                SettingsButton(
                    category=SettingsCategory.ACCOUNT_SETTINGS, account_id=self.account.id
                )
            )

    async def redeem_codes(self, i: Interaction, *, codes: list[str], button: Button) -> None:
        await button.set_loading_state(i, embed=self.cooldown_embed)

        embed = await self.account.client.redeem_codes(
            codes, locale=self.locale, skip_redeemed=False
        )
        if embed is None:
            return await button.unset_loading_state(i, embed=self.start_embed)
        await button.unset_loading_state(i, embed=embed)


class RedeemCodesButton(Button[RedeemUI]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="redeem_codes_button.label"),
            emoji=GIFT_OUTLINE,
            style=ButtonStyle.blurple,
            custom_id="redeem_codes",
        )

    async def callback(self, i: Interaction) -> None:
        modal = GiftCodeModal(title=LocaleStr(key="gift_code_modal.title"))
        modal.translate(self.view.locale)
        await i.response.send_modal(modal)

        timed_out = await modal.wait()
        if timed_out:
            return

        codes = (
            modal.code_1.value,
            modal.code_2.value,
            modal.code_3.value,
            modal.code_4.value,
            modal.code_5.value,
        )
        # Extract codes from urls
        codes = [code.split("code=")[1] if "code=" in code else code for code in codes]
        await self.view.redeem_codes(i, codes=codes, button=self)


class RedeemAllAvailableCodesButton(Button[RedeemUI]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="redeem_all_available_codes_button_label"),
            style=ButtonStyle.blurple,
            emoji=REDEEM_GIFT,
            custom_id="redeem_all",
        )

    async def callback(self, i: Interaction) -> None:
        await self.view.redeem_codes(i, codes=self.view.available_codes, button=self)
