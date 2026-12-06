from __future__ import annotations

from typing import TYPE_CHECKING

from hoyo_buddy.db import Settings, get_locale
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui import ClassicSessionView, SessionState, ToggleButton

if TYPE_CHECKING:
    from discord import Member, User

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class TeamCardSettingsView(ClassicSessionView[SessionState]):
    kind = "team_card_settings"
    state_model = SessionState

    def __init__(
        self, settings: Settings, *, author: User | Member, locale: Locale, sid: str | None = None
    ) -> None:
        super().__init__(SessionState(author_id=author.id), sid=sid, author=author, locale=locale)
        self.settings = settings
        self._add_items()

    @classmethod
    async def restore(
        cls, sid: str, state: SessionState, i: Interaction
    ) -> TeamCardSettingsView | None:
        settings = await Settings.get(user_id=state.author_id)
        return cls(settings, author=i.user, locale=await get_locale(i), sid=sid)

    def _add_items(self) -> None:
        self.add_item(
            TeamCardDarkModeButton(current_toggle=self.settings.team_card_dark_mode, row=0)
        )

    async def start(self, i: Interaction) -> None:
        embed = DefaultEmbed(
            self.locale,
            title=LocaleStr(key="team_card_settings_embed_title"),
            description=LocaleStr(key="team_card_settings_embed_description"),
        )
        await self.save(i)
        await i.response.send_message(embed=embed, view=self, ephemeral=True)
        self.message = await i.original_response()


class TeamCardDarkModeButton(ToggleButton[TeamCardSettingsView]):
    def __init__(self, *, current_toggle: bool, row: int) -> None:
        super().__init__(
            current_toggle,
            LocaleStr(key="profile.team_dark_mode.button.label"),
            custom_id="profile_team_dark_mode",
            row=row,
        )

    async def callback(self, i: Interaction) -> None:
        await super().callback(i, edit=True)
        # A queryset update would leave the cached Settings that restores read stale
        self.view.settings.team_card_dark_mode = self.current_toggle
        await self.view.settings.save(update_fields=("team_card_dark_mode",))
