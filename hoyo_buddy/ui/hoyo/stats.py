from __future__ import annotations

from typing import TYPE_CHECKING, Any

import genshin
from genshin.models.hoyolab.record import PlanetRecordCard

from hoyo_buddy.db import get_dyk
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.emojis import get_game_emoji
from hoyo_buddy.enums import Game
from hoyo_buddy.exceptions import FeatureNotImplementedError
from hoyo_buddy.icons import get_game_icon
from hoyo_buddy.l10n import EnumStr, LocaleStr
from hoyo_buddy.ui import Select, SelectOption, View
from hoyo_buddy.utils import blur_uid

if TYPE_CHECKING:
    from genshin.models import RecordCard

    from hoyo_buddy.db import HoyoAccount
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction, User


def get_label(card: RecordCard) -> str:
    if not card.nickname:
        return blur_uid(card.uid)
    return f"{card.nickname} ({blur_uid(card.uid)})"


class StatsView(View):
    def __init__(
        self, accounts: list[HoyoAccount], current_account_id: int, *, author: User, locale: Locale
    ) -> None:
        super().__init__(author=author, locale=locale)
        self.accounts = accounts
        self.account = next((acc for acc in accounts if acc.uid == current_account_id), accounts[0])
        self.add_item(AccountSwitcher(accounts, self.account))

    def _get_user_embed(
        self, *, level: int, fields: dict[str, Any], avatar: str | None
    ) -> DefaultEmbed:
        embed = DefaultEmbed(
            self.locale,
            title=self.account.display,
            description=LocaleStr(key="N_level", mi18n_game=Game.GENSHIN, N=level or "?"),
        )
        for key, value in fields.items():
            embed.add_field(name=LocaleStr(key=key, mi18n_game=self.account.game), value=str(value))

        embed.set_thumbnail(url=avatar)
        embed.set_author(name=EnumStr(self.account.game), icon_url=get_game_icon(self.account.game))
        return embed

    def get_genshin_user_embed(
        self, genshin_user: genshin.models.PartialGenshinUserStats
    ) -> DefaultEmbed:
        stats = genshin_user.stats
        fields = {
            "active_day": stats.days_active,
            "achievement_complete_count": stats.achievements,
            "card_avatar_number": stats.characters,
            "card_spriral_abyss": stats.spiral_abyss,
            "full_fetter_avatar_num": stats.max_friendship_characters,
            "unlock_portal": stats.unlocked_waypoints,
            "unlock_secret_area": stats.unlocked_domains,
            "wind_god": stats.anemoculi,
            "geoculus": stats.geoculi,
            "electroculus": stats.electroculi,
            "dendroculus": stats.dendroculi,
            "hydro_god": stats.hydroculi,
            "pyroculus_number": stats.pyroculi,
            "magnificent_treasure_box_count": stats.luxurious_chests,
            "rarity_treasure_box_count": stats.precious_chests,
            "delicacy_treasure_box_count": stats.exquisite_chests,
            "general_treasure_box_count": stats.common_chests,
            "magic_chest_number": stats.remarkable_chests,
        }
        return self._get_user_embed(
            level=genshin_user.info.level, fields=fields, avatar=genshin_user.info.in_game_avatar
        )

    def get_hsr_user_embed(self, user: genshin.models.StarRailUserStats) -> DefaultEmbed:
        stats = user.stats
        fields = {
            "hsr_active_day": stats.active_days,
            "hsr_get_account_count": stats.avatar_num,
            "hsr_achievement_complete_count": stats.achievement_num,
            "hsr_all_chest_count": stats.chest_num,
            "hsr_dream_paster_num": stats.dreamscape_pass_sticker,
        }
        return self._get_user_embed(
            level=user.info.level, fields=fields, avatar=user.in_game_avatar
        )

    def get_zzz_user_embed(
        self, user: genshin.models.ZZZUserStats, card: genshin.models.RecordCard | None
    ) -> DefaultEmbed:
        stats = user.stats
        fields = {
            "active_days": stats.active_days,
            "avatar_num": stats.character_num,
            "buddy_num": stats.bangboo_obtained,
            "cur_period_zone_layer_count": stats.shiyu_defense_frontiers,
            "achievement_count": stats.achievement_count,
        }
        if stats.hia_coin is not None:
            fields["commemorative_coins_list"] = stats.hia_coin.num
        return self._get_user_embed(
            level=card.level if card is not None else 0, fields=fields, avatar=user.in_game_avatar
        )

    def get_honkai_user_embed(self, user: genshin.models.HonkaiUserStats) -> DefaultEmbed:
        stats = user.stats
        fields = {
            "active_day_number": stats.active_days,
            "suit_number": stats.outfits,
            "armor_number": stats.battlesuits,
            "sss_armor_number": stats.battlesuits_SSS,
            "weapon_number": stats.weapons,
            "weapon_number_5": stats.weapons_5star,
            "stigmata_number": stats.stigmata,
            "stigmata_number_5": stats.stigmata_5star,
            "explain_text_2": stats.abyss.score,
            "explain_text_4": stats.memorial_arena.score,
        }
        return self._get_user_embed(
            level=user.info.level, fields=fields, avatar=user.info.in_game_avatar
        )

    def get_planet_user_embed(
        self,
        user: genshin.models.PlanetUser,
        stats: genshin.models.PlanetStats,
        card: PlanetRecordCard | None,
    ) -> DefaultEmbed:
        codex = stats.codex
        fields: dict[str, Any] = {}
        if card is not None:
            fields |= {
                "resident_days": card.days_active,
                "acquainted_npc_num": card.residents,
                "house_score": card.home_rating,
            }
        fields |= {
            "stat_tree": user.planet_tree_level,
            "codex_score": codex.score,
            "codex_collect_ratio": (
                f"{codex.progress.collected}/{codex.progress.total} ({codex.progress.percent}%)"
            ),
        }
        fields |= {
            f"category_{category.type.value}": f"{category.collected}/{category.total}"
            for category in codex.categories
            if category.type is not genshin.models.PlanetCodexType.UNKNOWN
        }
        # role/basicInfo returned level 0 for an account its record card shows as level 1
        return self._get_user_embed(
            level=card.level if card is not None else 0, fields=fields, avatar=user.icon
        )

    async def start(self, i: Interaction, *, acc_select: AccountSwitcher | None = None) -> None:
        client = self.account.client
        client.set_lang(self.locale)

        if self.account.game is Game.GENSHIN:
            user = await client.get_partial_genshin_user(self.account.uid)
            embed = self.get_genshin_user_embed(user)
        elif self.account.game is Game.STARRAIL:
            user = await client.get_starrail_user(self.account.uid)
            embed = self.get_hsr_user_embed(user)
        elif self.account.game is Game.ZZZ:
            # getGameRecordCard doesn't return cards from other server regions of the same game
            # don't know how to handle this yet, so allow card to be None for now
            record_cards = await client.get_record_cards()
            card = next((card for card in record_cards if card.uid == self.account.uid), None)
            user = await client.get_zzz_user(self.account.uid)
            embed = self.get_zzz_user_embed(user, card)
        elif self.account.game is Game.HONKAI:
            user = await client.get_honkai_user(self.account.uid)
            embed = self.get_honkai_user_embed(user)
        elif self.account.game is Game.PETIT_PLANET:
            record_cards = await client.get_record_cards()
            card = next(
                (
                    card
                    for card in record_cards
                    if isinstance(card, PlanetRecordCard) and card.uid == self.account.uid
                ),
                None,
            )
            user = await client.get_planet_user(self.account.uid)
            stats = await client.get_planet_stats(self.account.uid)
            embed = self.get_planet_user_embed(user, stats, card)
        else:
            raise FeatureNotImplementedError(game=self.account.game)

        if acc_select is not None:
            await acc_select.unset_loading_state(i, embed=embed)
        else:
            await i.followup.send(embed=embed, view=self, content=await get_dyk(i))

        self.message = await i.original_response()


class AccountSwitcher(Select[StatsView]):
    def __init__(self, accounts: list[HoyoAccount], account: HoyoAccount) -> None:
        super().__init__(
            placeholder=LocaleStr(key="account_select_placeholder"),
            options=[
                SelectOption(
                    label=acc.display,
                    value=f"{acc.uid}_{acc.game}",
                    emoji=get_game_emoji(acc.game),
                    default=acc == account,
                )
                for acc in accounts
            ],
        )

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        uid, game = self.values[0].split("_")
        account = next(
            (acc for acc in self.view.accounts if acc.uid == int(uid) and acc.game == game), None
        )
        if account is None:
            msg = f"Account not found for {uid} in {game}"
            raise ValueError(msg)

        self.view.account = account
        await self.view.start(i, acc_select=self)
