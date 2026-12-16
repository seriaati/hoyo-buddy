from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

import discord
import genshin
import pydantic

from hoyo_buddy import ui
from hoyo_buddy.constants import (
    ACCOMPANY_SUPPORT_GAMES,
    MIMO_SUPPORT_GAMES,
    ZZZ_AVATAR_BATTLE_TEMP_JSON,
    get_hl_disc_substats,
    locale_to_hoyo_lang,
)
from hoyo_buddy.db.models import CustomImage, JSONFile, Settings
from hoyo_buddy.db.models.hoyo_account import HoyoAccount
from hoyo_buddy.db.models.notif_settings import AccountNotifSettings
from hoyo_buddy.db.utils import get_card_settings, get_locale, is_supporter
from hoyo_buddy.enums import Game
from hoyo_buddy.exceptions import NoAccountFoundError
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui.hoyo.profile.image_settings import (
    get_default_art,
    get_default_art_fallback,
    get_zzz_default_art,
)
from hoyo_buddy.ui.hoyo.profile.templates import TEMPLATES
from hoyo_buddy.ui.settings.accompany import AccompanySettingsContainer
from hoyo_buddy.ui.settings.account import AccountSettingsContainer, MimoSettingsContainer
from hoyo_buddy.ui.settings.card import (
    ApplyToAllButton,
    BulkCardSettingsContainer,
    CardSettingsContainer,
    TeamCardSettingsContainer,
)
from hoyo_buddy.ui.settings.image import ImageSettingsContainer, ImageType
from hoyo_buddy.ui.settings.notification import (
    MimoNotificationSettingsContainer,
    NotificationSettingsContainer,
)
from hoyo_buddy.ui.settings.user import UserSettingsContainer

from ._common import AccountSelect

if TYPE_CHECKING:
    from hoyo_buddy.db.models.card_settings import CardSettings
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Character, Interaction


class SettingsCategory(StrEnum):
    USER_SETTINGS = "user_settings_title"
    ACCOUNT_SETTINGS = "account_settings_title"
    MIMO_SETTINGS = "mimo_title"
    ACCOMPANY_SETTINGS = "accompany_settings_title"
    NOTIFICATION_SETTINGS = "notification_settings_button_label"
    MIMO_NOTIFICATION_SETTINGS = "mimo_notification_settings"


ACCOUNT_SELECT_CATEGORIES: set[SettingsCategory] = {
    SettingsCategory.ACCOUNT_SETTINGS,
    SettingsCategory.MIMO_SETTINGS,
    SettingsCategory.ACCOMPANY_SETTINGS,
    SettingsCategory.NOTIFICATION_SETTINGS,
    SettingsCategory.MIMO_NOTIFICATION_SETTINGS,
}


def _is_accompany_account(account: HoyoAccount) -> bool:
    return account.game in ACCOMPANY_SUPPORT_GAMES and account.region is genshin.Region.OVERSEAS


class CategorySelect(ui.Select["SettingsView"]):
    def __init__(self, current: SettingsCategory) -> None:
        super().__init__(
            options=[
                ui.SelectOption(
                    label=LocaleStr(key=category.value),
                    value=category.value,
                    default=category == current,
                )
                for category in SettingsCategory
            ],
            custom_id="settings_category_select",
        )

    async def callback(self, i: Interaction) -> None:
        previous = self.view.category
        self.view.category = SettingsCategory(self.values[0])
        try:
            await self.view.update(i)
        except NoAccountFoundError:
            self.view.category = previous
            raise


class SettingsState(ui.SessionState):
    category: SettingsCategory = SettingsCategory.USER_SETTINGS
    account_id: int | None = None
    accompany_page_index: int = 0
    show_command_hint: bool = False
    """Whether the menu was opened from another command, so it points to /settings."""


class SettingsView(ui.SessionView[SettingsState]):
    kind = "settings"
    state_model = SettingsState

    def __init__(
        self,
        *,
        author: discord.User | discord.Member,
        locale: Locale,
        sid: str | None = None,
        state: SettingsState | None = None,
    ) -> None:
        super().__init__(
            state or SettingsState(author_id=author.id), sid=sid, author=author, locale=locale
        )

        # Attributes needed by containers
        self.settings: Settings
        self.account: HoyoAccount
        self.accounts: list[HoyoAccount]
        self.card_settings: CardSettings

    @property
    def category(self) -> SettingsCategory:
        return self.state.category

    @category.setter
    def category(self, value: SettingsCategory) -> None:
        self.state.category = value

    @property
    def accompany_page_index(self) -> int:
        return self.state.accompany_page_index

    @accompany_page_index.setter
    def accompany_page_index(self, value: int) -> None:
        self.state.accompany_page_index = value

    @classmethod
    async def restore(cls, sid: str, state: SettingsState, i: Interaction) -> SettingsView | None:
        view = cls(author=i.user, locale=await get_locale(i), sid=sid, state=state)
        try:
            await view._render(i)
        except NoAccountFoundError:
            return None
        return view

    async def _get_container(self, **kwargs) -> ui.Container:
        account: HoyoAccount = kwargs.get("account")  # pyright: ignore[reportAssignmentType]
        settings: Settings = kwargs.get("settings")  # pyright: ignore[reportAssignmentType]

        if self.category is SettingsCategory.USER_SETTINGS:
            return UserSettingsContainer(settings=settings)

        if self.category is SettingsCategory.ACCOUNT_SETTINGS:
            return AccountSettingsContainer(
                account=account, is_supporter=await is_supporter(account.user_id)
            )

        if self.category is SettingsCategory.MIMO_SETTINGS:
            return MimoSettingsContainer(
                account=account, is_supporter=await is_supporter(account.user_id)
            )

        if self.category is SettingsCategory.ACCOMPANY_SETTINGS:
            return await AccompanySettingsContainer.create(
                account=account,
                locale=self.locale,
                page_index=self.accompany_page_index,
                is_supporter=await is_supporter(account.user_id),
            )

        if self.category is SettingsCategory.NOTIFICATION_SETTINGS:
            return NotificationSettingsContainer(account=account)

        if self.category is SettingsCategory.MIMO_NOTIFICATION_SETTINGS:
            return MimoNotificationSettingsContainer(account=account)

        msg = f"Unknown settings category: {self.category}"
        raise ValueError(msg)

    async def _get_kwargs(self, i: Interaction) -> dict:
        if self.category is SettingsCategory.USER_SETTINGS:
            if hasattr(self, "settings"):
                return {"settings": self.settings}

            settings, _ = await Settings.get_or_create(user_id=i.user.id)
            return {"settings": settings}

        if self.category in ACCOUNT_SELECT_CATEGORIES:
            if hasattr(self, "accounts") and hasattr(self, "account"):
                account = self.account
                accounts = self.accounts
            else:
                accounts = await HoyoAccount.filter(user_id=i.user.id).prefetch_related(
                    "user", "notif_settings"
                )
                if not accounts:
                    raise NoAccountFoundError(list(Game))

                account = next(
                    (acc for acc in accounts if acc.id == self.state.account_id), None
                ) or next((acc for acc in accounts if acc.current), accounts[0])

            if (
                self.category
                in {SettingsCategory.MIMO_SETTINGS, SettingsCategory.MIMO_NOTIFICATION_SETTINGS}
                and account.game not in MIMO_SUPPORT_GAMES
            ):
                mimo_accounts = [acc for acc in accounts if acc.game in MIMO_SUPPORT_GAMES]
                if not mimo_accounts:
                    raise NoAccountFoundError(MIMO_SUPPORT_GAMES)
                account = next((acc for acc in mimo_accounts if acc.current), mimo_accounts[0])

            if self.category is SettingsCategory.ACCOMPANY_SETTINGS and not _is_accompany_account(
                account
            ):
                accompany_accounts = [acc for acc in accounts if _is_accompany_account(acc)]
                if not accompany_accounts:
                    raise NoAccountFoundError(list(ACCOMPANY_SUPPORT_GAMES))
                account = next(
                    (acc for acc in accompany_accounts if acc.current), accompany_accounts[0]
                )

            if self.category in {
                SettingsCategory.NOTIFICATION_SETTINGS,
                SettingsCategory.MIMO_NOTIFICATION_SETTINGS,
            }:
                for acc in accounts:
                    if acc.notif_settings is None:  # pyright: ignore[reportUnnecessaryComparison]
                        await AccountNotifSettings.create(account=acc)
                        await acc.fetch_related("notif_settings")

            return {"account": account, "accounts": accounts}

        msg = f"Unknown settings category: {self.category}"
        raise ValueError(msg)

    def _set_kwargs(self, **kwargs) -> None:
        if self.category is SettingsCategory.USER_SETTINGS:
            self.settings = kwargs["settings"]

        if self.category in ACCOUNT_SELECT_CATEGORIES:
            self.account = kwargs["account"]
            self.accounts = kwargs["accounts"]
            self.state.account_id = self.account.id

    async def update(self, i: Interaction) -> None:
        if not i.response.is_done():
            await i.response.defer(ephemeral=True)

        await self._render(i)
        await self.save(i)
        self.message = await i.edit_original_response(view=self)

    async def _render(self, i: Interaction) -> None:
        kwargs = await self._get_kwargs(i)
        self._set_kwargs(**kwargs)

        container = await self._get_container(**kwargs)
        container.add_item(
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large)
        )

        if self.category in ACCOUNT_SELECT_CATEGORIES:
            accounts = self.accounts

            if self.category is SettingsCategory.MIMO_SETTINGS:
                accounts = [acc for acc in accounts if acc.game in MIMO_SUPPORT_GAMES]
            if self.category is SettingsCategory.ACCOMPANY_SETTINGS:
                accounts = [acc for acc in accounts if _is_accompany_account(acc)]

            container.add_item(ui.ActionRow(AccountSelect(current=self.account, accounts=accounts)))
            container.add_item(
                discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small)
            )

        container.add_item(ui.ActionRow(CategorySelect(self.category)))
        if self.state.show_command_hint:
            hint = LocaleStr(key="menu_command_hint", command="</settings>")
            container.add_item(ui.TextDisplay(LocaleStr(custom_str="-# {hint}", hint=hint)))

        self.clear_items()
        self.add_item(container)


class CardSettingsCategory(StrEnum):
    CARD = "profile.card_settings.button.label"
    IMAGE = "profile.image_settings.button.label"
    TEAM = "card_settings_team_title"
    BULK = "card_settings_bulk_title"


class CardSettingsCategorySelect(ui.Select["CardSettingsView"]):
    def __init__(self, current: CardSettingsCategory) -> None:
        super().__init__(
            options=[
                ui.SelectOption(
                    label=LocaleStr(key=category.value),
                    value=category.value,
                    default=category == current,
                )
                for category in CardSettingsCategory
            ],
            custom_id="card_settings_category_select",
        )

    async def callback(self, i: Interaction) -> None:
        self.view.category = CardSettingsCategory(self.values[0])
        await self.view.update(i)


class CardSettingsState(ui.SessionState):
    character_id: str
    character_name: str
    game: Game
    category: CardSettingsCategory
    image_type: ImageType
    default_arts: dict[str, str | None] = pydantic.Field(default_factory=dict)
    """Default arts of the character the view was opened with, by `_art_key`."""
    applied: list[str] = pydantic.Field(default_factory=list)
    """Custom IDs of the apply to all buttons clicked since the container was last rebuilt."""


class CardSettingsView(ui.SessionView[CardSettingsState]):
    kind = "card_settings"
    state_model = CardSettingsState

    def __init__(
        self,
        *,
        card_settings: CardSettings,
        settings: Settings,
        character_name: str,
        game: Game,
        author: discord.User | discord.Member,
        locale: Locale,
        character: Character | None = None,
        category: CardSettingsCategory = CardSettingsCategory.CARD,
        image_type: ImageType = "build_card_image",
        sid: str | None = None,
        state: CardSettingsState | None = None,
    ) -> None:
        if state is None:
            state = CardSettingsState(
                author_id=author.id,
                character_id=card_settings.character_id,
                character_name=character_name,
                game=game,
                category=category,
                image_type=image_type,
            )
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.card_settings = card_settings
        self.settings = settings
        self.character_name = character_name
        self.game = game
        self.character = character
        self.custom_images: list[CustomImage] = []

    @property
    def category(self) -> CardSettingsCategory:
        return self.state.category

    @category.setter
    def category(self, value: CardSettingsCategory) -> None:
        self.state.category = value

    @property
    def image_type(self) -> ImageType:
        return self.state.image_type

    @image_type.setter
    def image_type(self, value: ImageType) -> None:
        self.state.image_type = value

    @classmethod
    async def restore(
        cls, sid: str, state: CardSettingsState, i: Interaction
    ) -> CardSettingsView | None:
        view = cls(
            card_settings=await get_card_settings(i.user.id, state.character_id, game=state.game),
            settings=await Settings.get(user_id=i.user.id),
            character_name=state.character_name,
            game=state.game,
            author=i.user,
            locale=await get_locale(i),
            sid=sid,
            state=state,
        )
        await view._render(i)
        return view

    @property
    def current_image(self) -> str | None:
        if self.image_type == "build_card_image":
            return self.card_settings.current_image
        return self.card_settings.current_team_image

    async def set_current_image(self, image_url: str | None) -> None:
        if self.image_type == "build_card_image":
            self.card_settings.current_image = image_url
            await self.card_settings.save(update_fields=("current_image",))
        else:
            self.card_settings.current_team_image = image_url
            await self.card_settings.save(update_fields=("current_team_image",))

    async def _fetch_custom_images(self, user_id: int) -> list[CustomImage]:
        if self.card_settings.custom_images:
            # Migrate legacy JSON-field images to CustomImage rows
            for url in self.card_settings.custom_images:
                await CustomImage.create(
                    user_id=user_id, character_id=self.card_settings.character_id, url=url
                )
            self.card_settings.custom_images = []
            await self.card_settings.save(update_fields=("custom_images",))

        return await CustomImage.filter(
            user_id=user_id, character_id=self.card_settings.character_id
        )

    @staticmethod
    def _art_key(image_type: ImageType, template: str, use_m3_art: bool) -> str:
        return f"{image_type}:{template}:{use_m3_art}"

    async def _get_default_art(self) -> str | None:
        key = self._art_key(
            self.image_type, self.card_settings.template, self.card_settings.use_m3_art
        )
        if key in self.state.default_arts:
            return self.state.default_arts[key]
        return await self._fetch_default_art(
            self.image_type, self.card_settings.template, self.card_settings.use_m3_art
        )

    async def _store_default_arts(self) -> None:
        """Keep the arts of the character for restores, which don't have the character object.

        They depend on its costume or outfit, which `get_default_art_fallback` doesn't know.
        """
        if self.character is None or self.state.default_arts:
            return

        image_types: tuple[ImageType, ...] = ("build_card_image", "team_card_image")
        for image_type in image_types:
            for template in TEMPLATES[self.game]:
                for use_m3_art in (False, True):
                    key = self._art_key(image_type, template, use_m3_art)
                    self.state.default_arts[key] = await self._fetch_default_art(
                        image_type, template, use_m3_art
                    )

    async def _fetch_default_art(
        self, image_type: ImageType, template: str, use_m3_art: bool
    ) -> str | None:
        if self.game is Game.ZZZ and image_type == "build_card_image":
            return await get_zzz_default_art(
                self.card_settings.character_id,
                template=template,
                use_m3_art=use_m3_art,
                character=self.character,
            )

        is_team = image_type == "team_card_image"
        if self.character is not None:
            return get_default_art(self.character, is_team=is_team, use_m3_art=use_m3_art)
        return await get_default_art_fallback(
            self.card_settings.character_id, game=self.game, is_team=is_team, use_m3_art=use_m3_art
        )

    async def update(self, i: Interaction, *, followup: bool = False) -> None:
        if not i.response.is_done():
            await i.response.defer(ephemeral=True)

        self.state.applied.clear()
        await self._store_default_arts()
        await self._render(i)
        await self.save(i)

        if followup:
            self.message = await i.followup.send(view=self, ephemeral=True, wait=True)
        else:
            self.message = await i.edit_original_response(view=self)

    async def _render(self, i: Interaction) -> None:
        lang = locale_to_hoyo_lang(self.locale)
        if self.game is Game.GENSHIN:
            gacha_data_filename = f"gi_gacha_data_{lang}.json"
        elif self.game is Game.STARRAIL:
            gacha_data_filename = f"hsr_gacha_data_{lang}.json"
        else:
            gacha_data_filename = f"zzz_gacha_data_{lang}.json"
        gacha_data: dict[str, dict[str, str]] = await JSONFile.read(gacha_data_filename, default={})

        container: ui.Container
        if self.category is CardSettingsCategory.IMAGE:
            self.custom_images = await self._fetch_custom_images(i.user.id)
            container = ImageSettingsContainer(
                card_settings=self.card_settings,
                character_name=self.character_name,
                game=self.game,
                gacha_data=gacha_data,
                custom_images=self.custom_images,
                image_type=self.image_type,
                default_art=await self._get_default_art(),
            )
        elif self.category is CardSettingsCategory.TEAM:
            container = TeamCardSettingsContainer(
                settings=self.settings, game=self.game, is_supporter=await is_supporter(i.user.id)
            )
        elif self.category is CardSettingsCategory.BULK:
            container = BulkCardSettingsContainer(
                card_settings=self.card_settings,
                character_name=self.character_name,
                game=self.game,
                is_supporter=await is_supporter(i.user.id),
            )
        else:
            agent_special_stat_map: dict[str, list[int]] = (
                await JSONFile.read(ZZZ_AVATAR_BATTLE_TEMP_JSON) if self.game is Game.ZZZ else {}
            )
            container = CardSettingsContainer(
                card_settings=self.card_settings,
                settings=self.settings,
                character_name=self.character_name,
                game=self.game,
                gacha_data=gacha_data,
                is_supporter=await is_supporter(i.user.id),
                hl_substats=get_hl_disc_substats(
                    self.card_settings.highlight_substats,
                    agent_special_stat_map.get(self.card_settings.character_id, []),
                ),
            )

        container.add_item(
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large)
        )
        container.add_item(ui.ActionRow(CardSettingsCategorySelect(self.category)))
        for item in container.walk_children():
            if isinstance(item, ApplyToAllButton) and item.custom_id in self.state.applied:
                item.mark_applied()

        self.clear_items()
        self.add_item(container)
