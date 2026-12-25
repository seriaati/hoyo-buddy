from __future__ import annotations

from typing import TYPE_CHECKING

import discord
import genshin

from hoyo_buddy import emojis, ui
from hoyo_buddy.constants import (
    AUTO_GACHA_IMPORT_SUPPORT_GAMES,
    AUTO_REDEEM_SUPPORT_GAMES,
    GENSHIN_OVERSEAS_SERVERS,
    MIMO_AUTO_DRAW_SUPPORT_GAMES,
)
from hoyo_buddy.enums import Game, MimoBuyScope, Platform
from hoyo_buddy.exceptions import NoMimoServerAccountError, SponsorPerkError
from hoyo_buddy.l10n import LocaleStr

from ._common import AccountToggleButton

if TYPE_CHECKING:
    from hoyo_buddy.db.models.hoyo_account import HoyoAccount
    from hoyo_buddy.types import Interaction

    from .view import SettingsView  # ruff:ignore[unused-import]


class MinimumMimoPointModal(ui.Modal):
    points = ui.Label(
        text=LocaleStr(key="mimo_minimum_point_label"), component=ui.TextInput(is_digit=True)
    )


class MinimumPointsButton(ui.Button["SettingsView"]):
    def __init__(self, *, current: int) -> None:
        super().__init__(
            style=discord.ButtonStyle.blurple,
            label=str(current),
            custom_id="settings_mimo_minimum_point",
        )
        self.current = current

    async def callback(self, i: Interaction) -> None:
        modal = MinimumMimoPointModal(title=LocaleStr(key="mimo_minimum_point_label"))
        modal.points.default = str(self.current)
        modal.translate(self.view.locale)
        await i.response.send_modal(modal)

        timed_out = await modal.wait()
        if timed_out:
            return

        points = int(modal.points.value)
        self.current = points

        self.view.account.mimo_minimum_point = points
        await self.view.account.save(update_fields=("mimo_minimum_point",))

        await self.view.update(i)


class MimoAutoBuySelect(ui.Select["SettingsView"]):
    def __init__(self, *, account: HoyoAccount) -> None:
        current = account.mimo_buy_scope.value if account.mimo_auto_buy else "off"
        super().__init__(
            custom_id="mimo_auto_buy_select",
            options=[
                ui.SelectOption(
                    label=LocaleStr(key="disabled_label"), value="off", default=current == "off"
                ),
                *(
                    ui.SelectOption(
                        label=LocaleStr(key=f"mimo_auto_buy.{scope.value}"),
                        value=scope.value,
                        default=current == scope.value,
                    )
                    for scope in MimoBuyScope
                ),
            ],
        )

    async def callback(self, i: Interaction) -> None:
        account = self.view.account
        account.mimo_auto_buy = self.values[0] != "off"
        if account.mimo_auto_buy:
            account.mimo_buy_scope = MimoBuyScope(self.values[0])
        await account.save(update_fields=("mimo_auto_buy", "mimo_buy_scope"))
        await self.view.update(i)


class MimoAutoDrawSelect(ui.Select["SettingsView"]):
    def __init__(self, *, account: HoyoAccount, is_supporter: bool) -> None:
        if not account.mimo_auto_draw:
            current = "off"
        elif is_supporter and account.mimo_draw_spare_only:
            current = "spare_only"
        else:
            current = "always"

        super().__init__(
            custom_id="mimo_auto_draw_select",
            options=[
                ui.SelectOption(
                    label=LocaleStr(key="disabled_label"), value="off", default=current == "off"
                ),
                *(
                    ui.SelectOption(
                        label=LocaleStr(key=f"mimo_auto_draw.{value}"),
                        value=value,
                        default=current == value,
                    )
                    for value in ("always", "spare_only")
                ),
            ],
            disabled=account.game not in MIMO_AUTO_DRAW_SUPPORT_GAMES,
        )
        self.is_supporter = is_supporter

    async def callback(self, i: Interaction) -> None:
        value = self.values[0]
        if value == "spare_only" and not self.is_supporter:
            raise SponsorPerkError(message=LocaleStr(key="mimo_auto_draw.sponsor_perk_message"))

        account = self.view.account
        account.mimo_auto_draw = value != "off"
        if account.mimo_auto_draw:
            account.mimo_draw_spare_only = value == "spare_only"
        await account.save(update_fields=("mimo_auto_draw", "mimo_draw_spare_only"))
        await self.view.update(i)


class MimoServerSelect(ui.Select["SettingsView"]):
    NOT_SELECTED = "none"

    def __init__(self, *, current: str | None) -> None:
        super().__init__(
            custom_id="mimo_server_select",
            options=[
                ui.SelectOption(
                    label=LocaleStr(key="mimo_server.not_selected"),
                    value=self.NOT_SELECTED,
                    default=current is None,
                ),
                *(
                    ui.SelectOption(
                        label=LocaleStr(key=f"genshin_server.{server}"),
                        value=server,
                        default=server == current,
                    )
                    for server in GENSHIN_OVERSEAS_SERVERS
                ),
            ],
        )

    async def callback(self, i: Interaction) -> None:
        await i.response.defer()

        view = self.view
        account = view.account
        server = None if self.values[0] == self.NOT_SELECTED else self.values[0]

        # HoYoLAB binds one game account per login, so accounts sharing a login share the setting
        same_login_accounts = [
            acc
            for acc in view.accounts
            if acc.game is Game.GENSHIN and acc.cookies == account.cookies
        ]

        if server is not None and await account.client.get_server_account(server) is None:
            # Put the dropdown back to the saved value
            await view.update(i)
            raise NoMimoServerAccountError(server)

        for acc in same_login_accounts:
            acc.mimo_server = server
            await acc.save(update_fields=("mimo_server",))
        await view.update(i)


class MimoAutoBuySnipeToggleButton(ui.EmojiToggleButton["SettingsView"]):
    def __init__(self, *, is_supporter: bool) -> None:
        super().__init__(
            current=is_supporter, custom_id="settings_mimo_auto_buy_snipe", disabled=is_supporter
        )

    async def callback(self, _: Interaction) -> None:
        raise SponsorPerkError(message=LocaleStr(key="mimo_auto_buy_snipe.sponsor_perk_message"))


def can_auto_redeem(account: HoyoAccount) -> bool:
    return account.game in AUTO_REDEEM_SUPPORT_GAMES and account.can_use_cookie_token


def can_auto_import_gacha(account: HoyoAccount) -> bool:
    return (
        account.game in AUTO_GACHA_IMPORT_SUPPORT_GAMES
        and account.platform is Platform.HOYOLAB
        and (account.game is not Game.GENSHIN or account.can_use_cookie_token)
    )


class AutoGachaImportToggleButton(AccountToggleButton):
    def __init__(self, *, current: bool, disabled: bool, is_supporter: bool) -> None:
        super().__init__(attr="auto_gacha_import", current=current, disabled=disabled)
        self.is_supporter = is_supporter

    async def callback(self, i: Interaction) -> None:
        if not self.is_supporter:
            raise SponsorPerkError(message=LocaleStr(key="auto_gacha_import_sponsor_perk_message"))
        await super().callback(i)


class AccountSettingsContainer(ui.DefaultContainer["SettingsView"]):
    def __init__(self, *, account: HoyoAccount, is_supporter: bool) -> None:
        super().__init__(
            ui.TextDisplay(
                LocaleStr(
                    custom_str="# {title}\n{desc}",
                    title=LocaleStr(key="account_settings_title"),
                    desc=LocaleStr(key="account_settings_desc"),
                )
            ),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            ui.Section(
                ui.TextDisplay(
                    LocaleStr(
                        custom_str="### {emoji} {desc}",
                        emoji=emojis.LANGUAGE,
                        desc=LocaleStr(key="public_account_desc"),
                    )
                ),
                accessory=AccountToggleButton(attr="public", current=account.public),
            ),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            ui.Section(
                ui.TextDisplay(
                    LocaleStr(
                        custom_str="### {emoji} {desc}",
                        emoji=emojis.FREE_CANCELLATION,
                        desc=LocaleStr(key="daily_checkin_desc"),
                    )
                ),
                accessory=AccountToggleButton(attr="daily_checkin", current=account.daily_checkin),
            ),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            ui.Section(
                ui.TextDisplay(
                    LocaleStr(
                        custom_str="### {emoji} {desc}",
                        emoji=emojis.REDEEM_GIFT,
                        desc=LocaleStr(key="redeem_code_desc"),
                    )
                ),
                accessory=AccountToggleButton(
                    attr="auto_redeem",
                    current=account.auto_redeem,
                    disabled=not can_auto_redeem(account),
                ),
            ),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            ui.Section(
                ui.TextDisplay(
                    LocaleStr(
                        custom_str="### {emoji} {desc}",
                        emoji=emojis.REFRESH,
                        desc=LocaleStr(key="auto_gacha_import_desc"),
                    )
                ),
                accessory=AutoGachaImportToggleButton(
                    current=account.auto_gacha_import,
                    disabled=not can_auto_import_gacha(account),
                    is_supporter=is_supporter,
                ),
            ),
        )

        if account.game is Game.PETIT_PLANET:
            for attr, emoji in (
                ("collect_market", emojis.PAYMENTS),
                ("share_star_code", emojis.PUBLISH),
            ):
                self.add_item(
                    discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small)
                )
                self.add_item(
                    ui.Section(
                        ui.TextDisplay(
                            LocaleStr(
                                custom_str="### {emoji} {desc}",
                                emoji=emoji,
                                desc=LocaleStr(key=f"{attr}_desc"),
                            )
                        ),
                        accessory=AccountToggleButton(attr=attr, current=getattr(account, attr)),
                    )
                )


class MimoSettingsContainer(ui.DefaultContainer["SettingsView"]):
    def __init__(self, *, account: HoyoAccount, is_supporter: bool) -> None:
        super().__init__(
            ui.TextDisplay(LocaleStr(custom_str="# {title}", title=LocaleStr(key="mimo_title"))),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            ui.Section(
                ui.TextDisplay(
                    LocaleStr(
                        custom_str="### {emoji} {title}\n{desc}",
                        emoji=emojis.GIFT_OUTLINE,
                        title=LocaleStr(key="mimo_auto_finish_and_claim_button_label"),
                        desc=LocaleStr(key="mimo_auto_finish_and_claim_desc"),
                    )
                ),
                accessory=AccountToggleButton(
                    attr="mimo_auto_task", current=account.mimo_auto_task
                ),
            ),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            ui.TextDisplay(
                LocaleStr(
                    custom_str="### {emoji} {title}\n{desc}",
                    emoji=emojis.SHOPPING_CART,
                    title=LocaleStr(key="mimo_auto_buy_button_label"),
                    desc=LocaleStr(key="mimo_auto_buy_desc"),
                )
            ),
            ui.ActionRow(MimoAutoBuySelect(account=account)),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            ui.Section(
                ui.TextDisplay(
                    LocaleStr(
                        custom_str="### {emoji} {title}\n{desc}",
                        emoji=emojis.REFRESH,
                        title=LocaleStr(key="mimo_auto_buy_snipe.title"),
                        desc=LocaleStr(key="mimo_auto_buy_snipe.desc"),
                    )
                ),
                accessory=MimoAutoBuySnipeToggleButton(is_supporter=is_supporter),
            ),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            ui.TextDisplay(
                LocaleStr(
                    custom_str="### {emoji} {title}\n{desc}",
                    emoji=emojis.PAYMENTS,
                    title=LocaleStr(key="mimo_auto_draw_button_label"),
                    desc=LocaleStr(key="mimo_auto_draw_desc"),
                )
            ),
            ui.ActionRow(MimoAutoDrawSelect(account=account, is_supporter=is_supporter)),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            ui.Section(
                ui.TextDisplay(
                    LocaleStr(
                        custom_str="### {emoji} {title}\n{desc}",
                        emoji=emojis.PUBLISH,
                        title=LocaleStr(key="mimo_minimum_point_label"),
                        desc=LocaleStr(key="mimo_minimum_point_desc"),
                    )
                ),
                accessory=MinimumPointsButton(current=account.mimo_minimum_point),
            ),
        )

        if account.game is Game.GENSHIN and account.region is genshin.Region.OVERSEAS:
            self.add_item(
                discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small)
            )
            self.add_item(
                discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small)
            )
            self.add_item(
                ui.TextDisplay(
                    LocaleStr(
                        custom_str="### {emoji} {title}\n{desc}",
                        emoji=emojis.LANGUAGE,
                        title=LocaleStr(key="mimo_server.title"),
                        desc=LocaleStr(key="mimo_server.desc"),
                    )
                )
            )
            self.add_item(ui.ActionRow(MimoServerSelect(current=account.mimo_server)))
