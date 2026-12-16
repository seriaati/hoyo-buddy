from __future__ import annotations

import datetime
import re
from typing import TYPE_CHECKING, Any, Literal, cast

import genshin
import pydantic
from discord import ButtonStyle
from discord.utils import format_dt
from seria.utils import create_bullet_list, shorten

from hoyo_buddy import ui
from hoyo_buddy.constants import HB_GAME_TO_GPY_GAME
from hoyo_buddy.db import HoyoAccount, get_locale
from hoyo_buddy.db.utils import get_dyk
from hoyo_buddy.embeds import DefaultEmbed
from hoyo_buddy.emojis import (
    BACK,
    BOOK_MULTIPLE,
    INFO,
    LEFT,
    MIMO_POINT_EMOJIS,
    PAYMENTS,
    REDEEM_GIFT,
    RIGHT,
    SHOPPING_CART,
    TASK_LIST,
)
from hoyo_buddy.enums import Game
from hoyo_buddy.exceptions import MimoUnavailableError
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.ui.settings.button import SettingsButton
from hoyo_buddy.ui.settings.view import SettingsCategory
from hoyo_buddy.utils import convert_code_to_redeem_url, ephemeral, get_mimo_task_str

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    import discord

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


POINT_HISTORY_PAGE_SIZE = 20
POINT_TYPE_TAG_KEYS: dict[int | genshin.models.MimoPointType, str] = {
    genshin.models.MimoPointType.MISSION: "point_detail_tag_task",
    genshin.models.MimoPointType.PRIZE_DRAW: "point_detail_tag_draw",
    genshin.models.MimoPointType.EXCHANGED: "point_detail_tag_exchange",
}


def is_valuable(reward: genshin.models.MimoLotteryReward | genshin.models.MimoShopItem) -> bool:
    match = re.search(r"^(\d[\d,]*)|[\D\s](\d[\d,]*)$", reward.name)
    return bool(match)


def parse_shop_items(raw: Mapping[str, Any]) -> list[genshin.models.MimoShopItem]:
    return [genshin.models.MimoShopItem(**i) for i in raw["exchange_award_list"]]


class MimoGameInfo(pydantic.BaseModel):
    id: int
    version_id: int
    start_time: datetime.datetime
    end_time: datetime.datetime


class MimoState(ui.SessionState):
    account_id: int
    dark_mode: bool
    mimo_game: MimoGameInfo | None = None
    """None until the view starts."""
    mode: Literal["main", "shop", "lottery", "point_history"] = "main"
    lottery_draw_disabled: bool = False
    point_history_operation: genshin.models.MimoPointOperation = (
        genshin.models.MimoPointOperation.INCOME
    )
    point_history_page: int = 1
    point_history_has_next: bool = False


class MimoView(ui.ClassicSessionView[MimoState]):
    kind = "mimo"
    state_model = MimoState
    stores_data = True

    def __init__(
        self,
        account: HoyoAccount,
        *,
        dark_mode: bool,
        author: discord.User | discord.Member,
        locale: Locale,
        sid: str | None = None,
        state: MimoState | None = None,
    ) -> None:
        if state is None:
            state = MimoState(author_id=author.id, account_id=account.id, dark_mode=dark_mode)
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.account = account
        self.client = account.client
        self.client.set_lang(self.locale)

        self.point_emoji = MIMO_POINT_EMOJIS.get(account.game, "")

    @classmethod
    async def restore(cls, sid: str, state: MimoState, i: Interaction) -> MimoView | None:
        account = await HoyoAccount.get_or_none(id=state.account_id)
        if account is None:
            return None
        await HoyoAccount.load_show_uid(account)
        view = cls(
            account,
            dark_mode=state.dark_mode,
            author=i.user,
            locale=await get_locale(i),
            sid=sid,
            state=state,
        )

        if state.mode == "main":
            view.add_main_items()
        elif state.mode == "shop":
            data = await cls.load_data(i, sid)
            if data is None:
                return None
            view.add_shop_items(parse_shop_items(data["shop_items"]), data["points"])
        elif state.mode == "lottery":
            view.add_lottery_items(draw_disabled=state.lottery_draw_disabled)
        else:
            view.add_point_history_items()
            view.update_point_history_buttons()
        return view

    @property
    def mimo_game(self) -> MimoGameInfo:
        return cast("MimoGameInfo", self.state.mimo_game)

    @property
    def point_history_operation(self) -> genshin.models.MimoPointOperation:
        return self.state.point_history_operation

    @point_history_operation.setter
    def point_history_operation(self, value: genshin.models.MimoPointOperation) -> None:
        self.state.point_history_operation = value

    @property
    def point_history_page(self) -> int:
        return self.state.point_history_page

    @point_history_page.setter
    def point_history_page(self, value: int) -> None:
        self.state.point_history_page = value

    def add_main_items(self) -> None:
        self.state.mode = "main"
        self.clear_items()
        self.add_item(FinishAndClaimButton())
        self.add_item(TaskButton())
        self.add_item(ViewShopButton())
        self.add_item(LotteryInfoButton())
        self.add_item(PointHistoryButton())
        self.add_item(InfoButton())
        self.add_item(
            SettingsButton(category=SettingsCategory.MIMO_SETTINGS, account_id=self.account.id)
        )
        self.add_item(
            SettingsButton(
                category=SettingsCategory.MIMO_NOTIFICATION_SETTINGS, account_id=self.account.id
            )
        )

    def add_shop_items(
        self, shop_items: Sequence[genshin.models.MimoShopItem], points: int
    ) -> None:
        self.state.mode = "shop"
        self.clear_items()
        self.add_item(BackButton())
        self.add_item(ShopItemSelector(shop_items, points))

    async def save_shop_data(self, i: Interaction, raw_shop_items: Mapping[str, Any]) -> int:
        """Save the shop items for restores, and return the current point count."""
        points = await self.client.get_mimo_point_count()
        await self.save_data(i, {"shop_items": raw_shop_items, "points": points})
        return points

    def add_lottery_items(self, *, draw_disabled: bool) -> None:
        self.state.mode = "lottery"
        self.state.lottery_draw_disabled = draw_disabled
        self.clear_items()
        self.add_item(BackButton())
        self.add_item(LotteryDrawButton(disabled=draw_disabled))

    def add_point_history_items(self) -> None:
        self.state.mode = "point_history"
        self.clear_items()
        self.add_item(PointHistoryOperationSelector(self.point_history_operation))
        self.add_item(PointHistoryPrevButton())
        self.add_item(PointHistoryNextButton())
        self.add_item(BackButton())

    def update_point_history_buttons(self) -> None:
        prev_button: PointHistoryPrevButton = self.get_item("mimo_point_history_prev")
        next_button: PointHistoryNextButton = self.get_item("mimo_point_history_next")
        prev_button.disabled = self.point_history_page == 1
        next_button.disabled = not self.state.point_history_has_next

    @property
    def game_id(self) -> int:
        return self.mimo_game.id

    @property
    def version_id(self) -> int:
        return self.mimo_game.version_id

    def create_task_bullet_list(self, tasks: Sequence[genshin.models.MimoTask]) -> str:
        return create_bullet_list([get_mimo_task_str(task, self.account.game) for task in tasks])

    def add_task_fields(
        self, embed: DefaultEmbed, tasks: Sequence[genshin.models.MimoTask], name: LocaleStr
    ) -> DefaultEmbed:
        tasks_: list[genshin.models.MimoTask] = []
        bullet_lists: list[str] = []
        for task in tasks:
            if len(self.create_task_bullet_list([*tasks_, task])) <= 1024:
                tasks_.append(task)
            else:
                bullet_lists.append(self.create_task_bullet_list(tasks_))
                tasks_ = [task]

        if tasks_:
            bullet_lists.append(self.create_task_bullet_list(tasks_))

        show_num = len(bullet_lists) > 1
        for i, bullet_list in enumerate(bullet_lists, start=1):
            name_ = LocaleStr(custom_str="{name} ({i})", name=name, i=i) if show_num else name
            embed.add_field(name=name_, value=bullet_list, inline=False)

        return embed

    async def get_tasks_embed(self, *, points: int | None = None) -> DefaultEmbed:
        try:
            points = points or await self.client.get_mimo_point_count()
        except ValueError as e:
            raise MimoUnavailableError(self.account.game) from e

        tasks = await self.client.get_mimo_tasks(game_id=self.game_id, version_id=self.version_id)

        embed = DefaultEmbed(
            self.locale,
            title=LocaleStr(
                custom_str="{title} ({start} - {end})",
                title=LocaleStr(key="mimo_tasks_button_label"),
                start=self.mimo_game.start_time.strftime("%m/%d"),
                end=self.mimo_game.end_time.strftime("%m/%d"),
            ),
            description=f"{points} {self.point_emoji}",
        )
        embed = self.add_task_fields(
            embed,
            [task for task in tasks if task.status is genshin.models.MimoTaskStatus.FINISHED],
            LocaleStr(key="mimo_task_status_claimable"),
        )
        embed = self.add_task_fields(
            embed,
            [task for task in tasks if task.status is genshin.models.MimoTaskStatus.ONGOING],
            LocaleStr(key="going", mi18n_game=Game.GENSHIN),
        )
        embed = self.add_task_fields(
            embed,
            [task for task in tasks if task.status is genshin.models.MimoTaskStatus.CLAIMED],
            LocaleStr(key="notes-card.gi.expedition-finished"),
        )
        return embed.add_acc_info(self.account)

    def get_shop_embed(
        self, points: int, shop_items: Sequence[genshin.models.MimoShopItem]
    ) -> DefaultEmbed:
        embed = DefaultEmbed(
            self.locale,
            title=LocaleStr(
                custom_str="{title} ({start} - {end})",
                title=LocaleStr(key="pc_modal_title_exchange", mi18n_game="mimo"),
                start=self.mimo_game.start_time.strftime("%m/%d"),
                end=self.mimo_game.end_time.strftime("%m/%d"),
            ),
            description=f"{points} {self.point_emoji}",
        )
        stock_str = LocaleStr(key="exchangePrizeLeft", mi18n_game="mimo").translate(self.locale)

        for shop_item in shop_items:
            if not is_valuable(shop_item):
                # Skip hoyolab decorations
                continue

            value = f"{shop_item.cost} {self.point_emoji}\n{stock_str} {shop_item.stock}"

            if shop_item.next_refresh_time.total_seconds() > 0:
                value += f"\n{LocaleStr(key='mimo_item_available_time', time=shop_item.next_refresh_time).translate(self.locale)}"

            if shop_item.status is genshin.models.MimoShopItemStatus.LIMIT_REACHED:
                value += f"\n{
                    LocaleStr(
                        key='mimo_status', status=LocaleStr(key='exchangeLimit', mi18n_game='mimo')
                    ).translate(self.locale)
                }"
            elif shop_item.status is genshin.models.MimoShopItemStatus.SOLD_OUT:
                value += f"\n{
                    LocaleStr(
                        key='mimo_status',
                        status=LocaleStr(key='exchangeSoldOut', mi18n_game='mimo'),
                    ).translate(self.locale)
                }"

            embed.add_field(name=shop_item.name, value=value, inline=False)

        return embed.add_acc_info(self.account)

    def get_lottery_info_embed(self, lottery_info: genshin.models.MimoLotteryInfo) -> DefaultEmbed:
        embed = DefaultEmbed(
            self.locale,
            title=LocaleStr(key="pc_modal_title_lottery", mi18n_game="mimo"),
            description=f"{lottery_info.current_point} {self.point_emoji}",
        )
        embed.add_description(
            LocaleStr(
                key="lottery_remain",
                mi18n_game="mimo",
                point=lottery_info.cost,
                append=f" {lottery_info.limit_count - lottery_info.current_count}/{lottery_info.limit_count}",
            )
        )

        valuables: list[str] = [r.name for r in lottery_info.rewards if is_valuable(r)]
        embed.add_field(
            name=LocaleStr(key="lottery_modal_info_title", mi18n_game="mimo"),
            value=create_bullet_list(
                [
                    *valuables,
                    LocaleStr(
                        key="mimo_lottery_info_hoyolab_decos",
                        num=len(lottery_info.rewards) - len(valuables),
                    ).translate(self.locale),
                ]
            ),
        )
        return embed.add_acc_info(self.account)

    def get_point_history_embed(
        self, records: Sequence[genshin.models.MimoPointRecord]
    ) -> DefaultEmbed:
        embed = DefaultEmbed(
            self.locale, title=LocaleStr(key="pc_modal_title_point", mi18n_game="mimo")
        )
        if records:
            lines: list[str] = []
            for record in records:
                tag_key = POINT_TYPE_TAG_KEYS.get(record.point_type)
                tag = (
                    f"{LocaleStr(key=tag_key, mi18n_game='mimo').translate(self.locale)} "
                    if tag_key is not None
                    else ""
                )
                sign = "+" if record.operation is genshin.models.MimoPointOperation.INCOME else "-"
                lines.append(
                    f"{format_dt(record.created_at, 'd')} {tag}"
                    f"{shorten(record.description, 100)} {sign}{record.point} {self.point_emoji}"
                )
            embed.description = create_bullet_list(lines)
        else:
            embed.description = LocaleStr(key="point_detail_no_data", mi18n_game="mimo").translate(
                self.locale
            )

        embed.set_footer(
            text=LocaleStr(key="mimo_point_history_page_footer", page=self.point_history_page)
        )
        return embed.add_acc_info(self.account)

    async def update_point_history(self, i: Interaction) -> None:
        records = await self.client.get_mimo_point_history(
            self.point_history_operation,
            page=self.point_history_page,
            page_size=POINT_HISTORY_PAGE_SIZE,
            game_id=self.game_id,
            version_id=self.version_id,
        )

        self.state.point_history_has_next = len(records) >= POINT_HISTORY_PAGE_SIZE
        self.update_point_history_buttons()

        embed = self.get_point_history_embed(records)
        await i.edit_original_response(embed=embed, view=self)

    async def start(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))

        mimo_games = await self.client.get_mimo_games()
        mimo_game = next(
            (game for game in mimo_games if game.game == HB_GAME_TO_GPY_GAME[self.account.game]),
            None,
        )
        if mimo_game is None:
            raise MimoUnavailableError(self.account.game)

        self.state.mimo_game = MimoGameInfo(
            id=mimo_game.id,
            version_id=mimo_game.version_id,
            start_time=mimo_game.start_time,
            end_time=mimo_game.end_time,
        )
        self.add_main_items()

        embed = await self.get_tasks_embed(points=mimo_game.point)
        await self.save(i)
        await i.followup.send(content=await get_dyk(i), embed=embed, view=self)
        self.message = await i.original_response()


class TaskButton(ui.Button[MimoView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="mimo_tasks_button_label"),
            row=1,
            emoji=TASK_LIST,
            custom_id="mimo_tasks",
        )

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        embed = await self.view.get_tasks_embed()
        await self.unset_loading_state(i, embed=embed)


class FinishAndClaimButton(ui.Button[MimoView]):
    def __init__(self) -> None:
        super().__init__(
            style=ButtonStyle.blurple,
            label=LocaleStr(key="mimo_finish_and_claim_button_label"),
            row=0,
            emoji=REDEEM_GIFT,
            custom_id="mimo_finish_and_claim",
        )

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        await self.view.client.finish_and_claim_mimo_tasks(
            game_id=self.view.game_id, version_id=self.view.version_id
        )
        embed = await self.view.get_tasks_embed()
        await self.unset_loading_state(i, embed=embed)


class ViewShopButton(ui.Button[MimoView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="mimo_view_shop_button_label"),
            row=1,
            emoji=SHOPPING_CART,
            custom_id="mimo_view_shop",
        )

    async def callback(self, i: Interaction) -> None:
        await i.response.defer()

        view = self.view
        raw_shop_items = await view.client.get_mimo_shop_items(
            game_id=view.mimo_game.id, version_id=view.mimo_game.version_id, raw=True
        )
        shop_items = parse_shop_items(raw_shop_items)
        points = await view.save_shop_data(i, raw_shop_items)
        view.add_shop_items(shop_items, points)

        embed = view.get_shop_embed(points, shop_items)
        await i.edit_original_response(embed=embed, view=view)


class BuyItemModal(ui.Modal):
    amount: ui.Label[ui.TextInput] = ui.Label(
        text=LocaleStr(key="mimo_buy_item_amount_label"),
        component=ui.TextInput(is_digit=True, min_value=1, default="1"),
    )

    def __init__(self, item: genshin.models.MimoShopItem) -> None:
        super().__init__(title=shorten(item.name, 45))
        self.amount.max_value = item.user_count


class ShopItemSelector(ui.PaginatorSelect[MimoView]):
    def __init__(self, shop_items: Sequence[genshin.models.MimoShopItem], points: int) -> None:
        super().__init__(
            options=self.get_options(shop_items, points),
            placeholder=LocaleStr(key="mimo_buy_item_select_placeholder"),
            custom_id="mimo_shop_item_selector",
        )
        self.shop_items = shop_items

    def get_options(
        self, shop_items: Sequence[genshin.models.MimoShopItem], points: int
    ) -> list[ui.SelectOption]:
        options: list[ui.SelectOption] = []

        for reward in sorted(shop_items, key=is_valuable, reverse=True):
            if (
                reward.status is not genshin.models.MimoShopItemStatus.EXCHANGEABLE
                or reward.cost > points
            ):
                continue

            cost_str = LocaleStr(
                key="yatta_character_skill_energy_need_field_value", energy_need=reward.cost
            )
            stock_str = LocaleStr(
                key="exchangePrizeLeft", mi18n_game="mimo", append=f" {reward.stock}"
            )
            options.append(
                ui.SelectOption(
                    label=reward.name,
                    value=str(reward.id),
                    description=LocaleStr(
                        custom_str="{cost_str}, {stock_str}", cost_str=cost_str, stock_str=stock_str
                    ),
                )
            )

        return options

    async def callback(self, i: Interaction) -> Any:
        changed = self.update_page()
        if changed:
            return await i.response.edit_message(view=self.view)

        item_id = int(self.values[0])
        item = next((reward for reward in self.shop_items if reward.id == item_id), None)
        if item is None:
            msg = f"Shop item with ID {item_id} not found."
            raise ValueError(msg)

        modal = BuyItemModal(item)
        modal.translate(self.view.locale)
        await i.response.send_modal(modal)
        timed_out = await modal.wait()
        if timed_out:
            return None

        await self.set_loading_state(i)
        code = await self.view.client.buy_mimo_shop_item(
            item_id, game_id=self.view.game_id, version_id=self.view.version_id
        )

        if code:
            success = False
            if self.view.account.can_use_cookie_token:
                _, success = await self.view.client.redeem_code(code, locale=self.view.locale)
        else:
            success = True

        description = (
            LocaleStr(
                key="exchangeCodeTips",
                mi18n_game="mimo",
                append=f"\n{convert_code_to_redeem_url(code, game=self.view.account.game)}",
            )
            if not success
            else LocaleStr(key="mimo_draw_redeem_success")
        )

        embed = DefaultEmbed(self.view.locale, title=item.name, description=description)
        embed.set_thumbnail(url=item.icon)
        await i.followup.send(embed=embed, ephemeral=True)

        raw_shop_items = await self.view.client.get_mimo_shop_items(
            game_id=self.view.mimo_game.id, version_id=self.view.mimo_game.version_id, raw=True
        )
        shop_items = parse_shop_items(raw_shop_items)
        points = await self.view.save_shop_data(i, raw_shop_items)

        shop_embed = self.view.get_shop_embed(points, shop_items)
        await self.unset_loading_state(i, embed=shop_embed)

        self.shop_items = shop_items
        self.options_before_split = self.get_options(shop_items, points)
        self.options = self.process_options()
        self.translate(self.view.locale)
        await i.edit_original_response(view=self.view)


class InfoButton(ui.Button[MimoView]):
    def __init__(self) -> None:
        super().__init__(emoji=INFO, row=0, custom_id="mimo_info")

    async def callback(self, i: Interaction) -> None:
        embed = DefaultEmbed(
            self.view.locale,
            title=LocaleStr(key="mimo_info_embed_title"),
            description=LocaleStr(key="mimo_info_embed_desc"),
        )
        embed.add_field(
            name=LocaleStr(key="mimo_auto_finish_and_claim_button_label"),
            value=LocaleStr(key="mimo_auto_finish_and_claim_desc"),
            inline=False,
        )
        embed.add_field(
            name=LocaleStr(key="mimo_auto_buy_button_label"),
            value=LocaleStr(key="mimo_auto_buy_desc"),
            inline=False,
        )
        embed.add_field(
            name=LocaleStr(key="mimo_auto_draw_button_label"),
            value=LocaleStr(key="mimo_auto_draw_desc"),
            inline=False,
        )
        await i.response.send_message(embed=embed, ephemeral=True)


class LotteryDrawButton(ui.Button[MimoView]):
    def __init__(self, *, disabled: bool) -> None:
        super().__init__(
            label=LocaleStr(key="homeLotteryBtnText", mi18n_game="mimo"),
            disabled=disabled,
            style=ButtonStyle.blurple,
            emoji=PAYMENTS,
            custom_id="mimo_lottery_draw",
        )

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        result = await self.view.client.draw_mimo_lottery(
            game_id=self.view.game_id, version_id=self.view.version_id
        )
        if result.code:
            success = False
            if self.view.account.can_use_cookie_token:
                _, success = await self.view.client.redeem_code(
                    result.code, locale=self.view.locale
                )
        else:
            success = True

        description = (
            LocaleStr(
                key="exchangeCodeTips",
                mi18n_game="mimo",
                append=f"\n{convert_code_to_redeem_url(result.code, game=self.view.account.game)}",
            )
            if not success
            else LocaleStr(key="mimo_draw_redeem_success")
        )

        result_embed = DefaultEmbed(
            self.view.locale, title=result.reward.name, description=description
        )
        result_embed.set_thumbnail(url=result.reward.icon)
        await i.followup.send(embed=result_embed, ephemeral=True)

        lottery_info = await self.view.client.get_mimo_lottery_info(
            game_id=self.view.game_id, version_id=self.view.version_id
        )
        embed = self.view.get_lottery_info_embed(lottery_info)
        draw_disabled = lottery_info.current_count >= lottery_info.limit_count
        self.original_disabled = draw_disabled
        self.view.state.lottery_draw_disabled = draw_disabled
        await self.unset_loading_state(i, embed=embed)


class LotteryInfoButton(ui.Button[MimoView]):
    def __init__(self) -> None:
        super().__init__(
            emoji=PAYMENTS,
            label=LocaleStr(key="pc_modal_title_lottery", mi18n_game="mimo"),
            row=1,
            custom_id="mimo_lottery_info",
        )

    async def callback(self, i: Interaction) -> None:
        await i.response.defer()
        view = self.view
        lottery_info = await view.client.get_mimo_lottery_info(
            game_id=view.game_id, version_id=view.version_id
        )
        embed = view.get_lottery_info_embed(lottery_info)
        view.add_lottery_items(draw_disabled=lottery_info.current_count >= lottery_info.limit_count)
        await i.edit_original_response(embed=embed, view=view)


class PointHistoryButton(ui.Button[MimoView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="pc_modal_title_point", mi18n_game="mimo"),
            row=1,
            emoji=BOOK_MULTIPLE,
            custom_id="mimo_point_history",
        )

    async def callback(self, i: Interaction) -> None:
        await i.response.defer()

        view = self.view
        view.point_history_operation = genshin.models.MimoPointOperation.INCOME
        view.point_history_page = 1
        view.add_point_history_items()

        await view.update_point_history(i)


class PointHistoryOperationSelector(ui.Select[MimoView]):
    def __init__(self, current: genshin.models.MimoPointOperation) -> None:
        super().__init__(
            options=[
                ui.SelectOption(
                    label=LocaleStr(key="point_detail_got", mi18n_game="mimo"),
                    value=str(genshin.models.MimoPointOperation.INCOME.value),
                    default=current is genshin.models.MimoPointOperation.INCOME,
                ),
                ui.SelectOption(
                    label=LocaleStr(key="point_detail_used", mi18n_game="mimo"),
                    value=str(genshin.models.MimoPointOperation.EXPENSE.value),
                    default=current is genshin.models.MimoPointOperation.EXPENSE,
                ),
            ],
            custom_id="mimo_point_history_operation",
        )

    async def callback(self, i: Interaction) -> None:
        await i.response.defer()

        view = self.view
        view.point_history_operation = genshin.models.MimoPointOperation(int(self.values[0]))
        view.point_history_page = 1
        self.update_options_defaults()

        await view.update_point_history(i)


class PointHistoryPrevButton(ui.Button[MimoView]):
    def __init__(self) -> None:
        super().__init__(
            emoji=LEFT,
            style=ButtonStyle.blurple,
            custom_id="mimo_point_history_prev",
            disabled=True,
        )

    async def callback(self, i: Interaction) -> None:
        await i.response.defer()
        self.view.point_history_page = max(self.view.point_history_page - 1, 1)
        await self.view.update_point_history(i)


class PointHistoryNextButton(ui.Button[MimoView]):
    def __init__(self) -> None:
        super().__init__(
            emoji=RIGHT,
            style=ButtonStyle.blurple,
            custom_id="mimo_point_history_next",
            disabled=True,
        )

    async def callback(self, i: Interaction) -> None:
        await i.response.defer()
        self.view.point_history_page += 1
        await self.view.update_point_history(i)


class BackButton(ui.Button[MimoView]):
    def __init__(self) -> None:
        super().__init__(emoji=BACK, custom_id="mimo_back", row=4)

    async def callback(self, i: Interaction) -> None:
        view = self.view
        view.add_main_items()
        await i.response.edit_message(view=view)
