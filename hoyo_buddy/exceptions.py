from __future__ import annotations

from typing import TYPE_CHECKING

from discord.app_commands.errors import AppCommandError
from discord.utils import format_dt

from .l10n import EnumStr, LocaleStr

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from .enums import ChallengeType, Game, Platform


class HoyoBuddyError(Exception):
    def __init__(self, *, title: LocaleStr | None = None, message: LocaleStr | None = None) -> None:
        self.title = title or LocaleStr(key="generic_error_title")
        self.message = message


class InvalidInputError(HoyoBuddyError):
    def __init__(self, reason: LocaleStr) -> None:
        super().__init__(title=LocaleStr(key="invalid_input_error_title"), message=reason)


class InvalidQueryError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="invalid_query_error_title"),
            message=LocaleStr(key="invalid_query_error_message"),
        )


class AccountNotFoundError(HoyoBuddyError, AppCommandError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="account_not_found_error_title"),
            message=LocaleStr(key="account_not_found_error_message"),
        )


class NoAccountFoundError(HoyoBuddyError):
    def __init__(self, games: Iterable[Game], platform: Platform | None = None) -> None:
        if platform is not None:
            message = LocaleStr(
                key="no_account_found_for_games_platform_error_message", platform=EnumStr(platform)
            )
        else:
            message = LocaleStr(key="no_account_found_for_games_error_message")

        super().__init__(
            title=LocaleStr(key="no_account_found_for_games_error_title"), message=message
        )
        self.games = games


class NoCardDataError(HoyoBuddyError):
    def __init__(self, character_name: str, character_id: str) -> None:
        super().__init__(
            title=LocaleStr(
                key="exceptions.card_not_ready_error.title", character_name=character_name
            ),
            message=LocaleStr(key="exceptions.card_not_ready_error.message"),
        )
        self.character_name = character_name
        self.character_id = character_id


class InvalidImageURLError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="invalid_image_url_error_title"),
            message=LocaleStr(key="invalid_image_url_error_message"),
        )


class InvalidColorError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="invalid_color_error_title"),
            message=LocaleStr(key="invalid_color_error_message"),
        )


class NSFWPromptError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="nsfw_prompt_error_title"),
            message=LocaleStr(key="nsfw_prompt_error_message"),
        )


class SponsorPerkError(HoyoBuddyError):
    """A free user reached a sponsor perk, shown with a button to view all sponsor perks."""

    def __init__(self, *, title: LocaleStr | None = None, message: LocaleStr) -> None:
        super().__init__(title=title or LocaleStr(key="sponsor_perk_error_title"), message=message)


class CustomImageLimitError(SponsorPerkError):
    def __init__(self, limit: int) -> None:
        super().__init__(
            title=LocaleStr(key="custom_image_limit_error_title"),
            message=LocaleStr(key="custom_image_limit_error_message", limit=limit),
        )


class AIImageLimitError(SponsorPerkError):
    def __init__(self, limit: int, reset_time: datetime) -> None:
        super().__init__(
            title=LocaleStr(key="ai_image_limit_error_title"),
            message=LocaleStr(
                key="ai_image_limit_error_message",
                limit=limit,
                reset_time=format_dt(reset_time, "R"),
            ),
        )


class NoCharsFoundError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="no_characters_found_error_title"),
            message=LocaleStr(key="no_characters_found_error_message"),
        )


class ActionInCooldownError(HoyoBuddyError):
    def __init__(self, available_time: datetime) -> None:
        super().__init__(
            title=LocaleStr(key="action_in_cooldown_error_title"),
            message=LocaleStr(
                key="action_in_cooldown_error_message",
                available_time=format_dt(available_time, "T"),
            ),
        )


class NoChallengeDataError(HoyoBuddyError):
    def __init__(self, challenge_type: ChallengeType) -> None:
        super().__init__(
            title=LocaleStr(key="no_challenge_data_err_title", challenge=EnumStr(challenge_type)),
            message=LocaleStr(
                key="no_challenge_data_err_message", challenge=EnumStr(challenge_type)
            ),
        )


class AIGenImageError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="ai_gen_image_error_title"),
            message=LocaleStr(key="ai_gen_image_error_message"),
        )


class DownloadImageFailedError(HoyoBuddyError):
    def __init__(self, url: str, status: int) -> None:
        super().__init__(
            title=LocaleStr(key="download_image_failed_error_title"),
            message=LocaleStr(key="download_image_failed_error_message", url=url, status=status),
        )


class AutocompleteNotDoneYetError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(title=LocaleStr(key="search_autocomplete_not_setup"))


class FeatureNotImplementedError(HoyoBuddyError):
    def __init__(self, *, platform: Platform | None = None, game: Game) -> None:
        message = (
            LocaleStr(key="not_implemented_error_only_game_message", game=EnumStr(game))
            if platform is None
            else LocaleStr(
                key="not_implemented_error_message", game=EnumStr(game), platform=EnumStr(platform)
            )
        )
        super().__init__(title=LocaleStr(key="not_implemented_error_title"), message=message)


class ThirdPartyCardTempError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="third_party_card_temp_error_title"),
            message=LocaleStr(key="third_party_card_temp_error_message"),
        )


class AuthkeyExtractError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="extract_authkey_error_title"),
            message=LocaleStr(key="extract_authkey_error_message"),
        )


class InvalidFileExtError(HoyoBuddyError):
    def __init__(self, file_format: str) -> None:
        super().__init__(
            title=LocaleStr(key="gacha_upload_invalid_file_error_title"),
            message=LocaleStr(
                key="gacha_upload_invalid_file_error_message", file_format=file_format
            ),
        )


class UIDMismatchError(HoyoBuddyError):
    def __init__(self, uid: int | str) -> None:
        super().__init__(
            title=LocaleStr(key="uid_mismatch_error_title"),
            message=LocaleStr(key="uid_mismatch_error_message", uid=uid),
        )


class NoGachaLogFoundError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="no_gacha_log_found_error_title"),
            message=LocaleStr(key="no_gacha_log_found_error_message"),
        )


class LeaderboardNotFoundError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(title=LocaleStr(key="leaderboard_not_found"))


class CannotUseAkashaGuildModeError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="akasha_guild_mode_not_supported"),
            message=LocaleStr(key="akasha_guild_mode_not_supported_desc"),
        )


class NotAnImageError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="not_an_image_error_title"),
            message=LocaleStr(key="not_an_image_error_message"),
        )


class MimoUnavailableError(HoyoBuddyError):
    def __init__(self, game: Game) -> None:
        super().__init__(message=LocaleStr(key="mimo_game_unavailable", game=EnumStr(game)))


class MimoServerNotSelectedError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(message=LocaleStr(key="mimo_server_not_selected_error"))


class NoMimoServerAccountError(HoyoBuddyError):
    def __init__(self, server: str) -> None:
        super().__init__(
            message=LocaleStr(
                key="mimo_no_server_account_error", server=LocaleStr(key=f"genshin_server.{server}")
            )
        )


class CantRedeemCodeError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(message=LocaleStr(key="redeeem_code.cookie_token_expired_description"))


class MissingPermissionsError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="missing_permissions_error_title"),
            message=LocaleStr(key="missing_permissions_error_message"),
        )


class BlockedByAutoModError(HoyoBuddyError):
    def __init__(self) -> None:
        super().__init__(
            title=LocaleStr(key="blocked_by_auto_mod_error_title"),
            message=LocaleStr(key="blocked_by_auto_mod_error_message"),
        )


class ImageFileTooLargeError(HoyoBuddyError):
    def __init__(self, size: int = 20) -> None:
        super().__init__(
            title=LocaleStr(key="image_file_too_large_error_title"),
            message=LocaleStr(key="image_file_too_large_error_message", size=size),
        )


class AccountGameMismatchError(HoyoBuddyError):
    def __init__(self, game: Game) -> None:
        super().__init__(
            title=LocaleStr(key="account_game_mismatch_error_title"),
            message=LocaleStr(key="account_game_mismatch_error_message", game=EnumStr(game)),
        )
        self.game = game
