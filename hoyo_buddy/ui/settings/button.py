from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from hoyo_buddy import emojis, ui
from hoyo_buddy.l10n import LocaleStr

from .view import SettingsCategory, SettingsState, SettingsView

if TYPE_CHECKING:
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


NOTIFICATION_CATEGORIES = {
    SettingsCategory.NOTIFICATION_SETTINGS,
    SettingsCategory.MIMO_NOTIFICATION_SETTINGS,
}


def get_settings_button_label(category: SettingsCategory) -> LocaleStr:
    if category in NOTIFICATION_CATEGORIES:
        return LocaleStr(key="notification_settings_button_label")
    return LocaleStr(key="fake_settings_button_label")


def get_settings_button_emoji(category: SettingsCategory) -> str:
    return emojis.BELL_OUTLINE if category in NOTIFICATION_CATEGORIES else emojis.SETTINGS


class SettingsButton(ui.Button):
    def __init__(
        self, *, category: SettingsCategory, account_id: int | None = None, row: int | None = 4
    ) -> None:
        super().__init__(
            label=get_settings_button_label(category),
            emoji=get_settings_button_emoji(category),
            style=discord.ButtonStyle.blurple,
            custom_id=f"open_settings_{category.name.lower()}",
            row=row,
        )
        self.category = category
        self.account_id = account_id

    async def callback(self, i: Interaction) -> None:
        await open_settings(
            i, locale=self.view.locale, category=self.category, account_id=self.account_id
        )


async def open_settings(
    i: Interaction, *, locale: Locale, category: SettingsCategory, account_id: int | None = None
) -> None:
    """Send the /settings menu in a new message, opened at a category and account."""
    await i.response.defer(ephemeral=True, thinking=True)
    state = SettingsState(
        author_id=i.user.id, category=category, account_id=account_id, show_command_hint=True
    )
    view = SettingsView(author=i.user, locale=locale, state=state)
    await view.update(i)
