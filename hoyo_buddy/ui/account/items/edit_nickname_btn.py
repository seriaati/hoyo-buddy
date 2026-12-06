from __future__ import annotations

from typing import TYPE_CHECKING

from discord import TextStyle

from hoyo_buddy.emojis import EDIT
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui import Button, Label, Modal, TextInput

if TYPE_CHECKING:
    from hoyo_buddy.types import Interaction

    from ..view import AccountManager
else:
    AccountManager = None


class NicknameModal(Modal):
    nickname: Label[TextInput] = Label(
        text=LocaleStr(key="nickname_modal_label"),
        component=TextInput(
            placeholder=LocaleStr(key="nickname_modal_placeholder"),
            required=False,
            style=TextStyle.short,
            max_length=32,
        ),
    )

    def __init__(self, current_nickname: str | None = None) -> None:
        super().__init__(title=LocaleStr(key="edit_nickname_modal_title"))
        self.nickname.default = current_nickname


class EditNicknameButton(Button[AccountManager]):
    def __init__(self) -> None:
        super().__init__(
            custom_id="edit_nickname", emoji=EDIT, label=LocaleStr(key="edit_nickname_modal_title")
        )

    async def callback(self, i: Interaction) -> None:
        account = self.view.selected_account
        if account is None:
            msg = "No account selected"
            raise ValueError(msg)

        modal = NicknameModal(account.nickname)
        modal.translate(self.view.locale)
        await i.response.send_modal(modal)
        timed_out = await modal.wait()
        if timed_out:
            return

        account.nickname = modal.nickname.value
        await account.save(update_fields=("nickname",))
        # Restores build the account select from the database, so it must show the new nickname
        self.view.update_account_options()
        await self.view.refresh(i, soft=True)
