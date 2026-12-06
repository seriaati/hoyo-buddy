from __future__ import annotations

from typing import TYPE_CHECKING

from discord import ButtonStyle

from hoyo_buddy.emojis import BOOK_MULTIPLE
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui import Button

if TYPE_CHECKING:
    from hoyo_buddy.types import Interaction

    from ..view import ProfileView
else:
    ProfileView = None


class PlayerInfoButton(Button[ProfileView]):
    def __init__(self, *, row: int) -> None:
        super().__init__(
            label=LocaleStr(key="profile.player_info.button.label"),
            style=ButtonStyle.blurple,
            emoji=BOOK_MULTIPLE,
            disabled=True,
            custom_id="profile_player_info",
            row=row,
        )

    async def callback(self, i: Interaction) -> None:
        self.view.show_player_ui()
        self.view.render(self.view.player_embed)
        await i.response.edit_message(attachments=[], view=self.view)
