from __future__ import annotations

import asyncio
import datetime
import itertools
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import discord
import pydantic
from discord import ButtonStyle
from discord.utils import format_dt
from genshin.models import PlanetGreenmarketType, PlanetShopCategory

from hoyo_buddy import ui
from hoyo_buddy.db import HoyoAccount, draw_locale, get_locale
from hoyo_buddy.db.models import PlanetCropPrice
from hoyo_buddy.draw.main_funcs import draw_item_list_card
from hoyo_buddy.embeds import DefaultEmbed, ErrorEmbed
from hoyo_buddy.emojis import LEFT, PETIT_PLANET_COIN, PUBLISH, REFRESH, RIGHT
from hoyo_buddy.l10n import LocaleStr
from hoyo_buddy.models import DrawInput, ItemWithTrailing

if TYPE_CHECKING:
    from collections.abc import Sequence

    import genshin

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.hoyo.clients.gpy import GenshinClient, PlanetMarket
    from hoyo_buddy.types import Interaction
    from hoyo_buddy.ui.discord.container import ContainerItem

LISTINGS_PER_PAGE = 5
OFFERS_AMOUNT = 5
GOODS_FILENAME = "planet_goods.webp"
ALL_CROPS_VALUE = "all"


def get_market_str(key: str) -> LocaleStr:
    return LocaleStr(key=key, mi18n_game="planet-market")


def _refresh_str(time: datetime.datetime) -> LocaleStr:
    return LocaleStr(key="planet_market_refresh_time", time=format_dt(time, "R"))


def _shop_value(category: PlanetShopCategory, ids: Sequence[int] = ()) -> str:
    return f"{category.value}:{','.join(map(str, ids))}"


def parse_shop_value(value: str) -> tuple[PlanetShopCategory, list[int]]:
    category, _, ids = value.partition(":")
    return PlanetShopCategory(int(category)), [int(id_) for id_ in ids.split(",") if id_]


class MarketTab(StrEnum):
    ASSISTANT = "nav_assistant"
    GREENMARKET = "nav_market"
    SHOP = "nav_shop"
    BEST_PRICES = "planet_market_best_prices"


class MarketCrop(pydantic.BaseModel):
    name: str
    icon: str
    price: int
    price_multiplier: float
    """Percentage of the usual price, 0 when the exact price is known."""


class MarketListing(pydantic.BaseModel):
    name: str
    icon: str
    price: int
    uid: int
    star_code: str
    is_stale: bool


class MarketOffer(pydantic.BaseModel):
    price: int
    star_code: str


class CropPrices(pydantic.BaseModel):
    name: str
    best: int | None = None
    average: float | None = None
    players: int = 0
    own: int | None = None


class MarketOption(pydantic.BaseModel):
    label: str
    value: str
    description: str | None = None


class AssistantData(pydantic.BaseModel):
    crops: list[MarketCrop]
    crop_refresh_time: datetime.datetime
    has_goods: bool
    goods_refresh_time: datetime.datetime


class BoardData(pydantic.BaseModel):
    listings: list[MarketListing]
    refresh_time: datetime.datetime
    filters: list[MarketOption]


class BestPricesData(pydantic.BaseModel):
    crops: dict[str, CropPrices]
    """Keyed by the values of `CropSelect`."""
    offers: list[MarketOffer]
    """Planets to sell the selected crop at, only filled in if the user shares their Star Code."""
    is_sharing: bool
    has_star_code: bool
    refresh_time: datetime.datetime


MarketData = AssistantData | BoardData | BestPricesData
DATA_MODELS: dict[MarketTab, type[MarketData]] = {
    MarketTab.ASSISTANT: AssistantData,
    MarketTab.GREENMARKET: BoardData,
    MarketTab.SHOP: BoardData,
    MarketTab.BEST_PRICES: BestPricesData,
}


def _get_no_results_text(locale: Locale) -> tuple[str, str]:
    text = get_market_str("market_search_empty").translate(locale)
    title, _, description = text.partition("<br>")
    return title, description


def get_no_results_embed(locale: Locale) -> ErrorEmbed:
    title, description = _get_no_results_text(locale)
    return ErrorEmbed(locale, title=title, description=description)


async def search_shop_items(client: GenshinClient, uid: int, query: str) -> list[MarketOption]:
    categories = list(PlanetShopCategory)
    results = await asyncio.gather(
        *(client.get_planet_market_options(category, query, uid=uid) for category in categories)
    )

    matches: list[MarketOption] = []
    for category, items in zip(categories, results, strict=True):
        # The same item is often listed under several IDs, each with its own listings
        ids_by_name: dict[str, list[int]] = {}
        for item in items:
            ids_by_name.setdefault(item.name, []).append(item.id)
        matches.extend(
            MarketOption(label=name, value=_shop_value(category, ids))
            for name, ids in ids_by_name.items()
        )
    return matches


async def fetch_crop_options(client: GenshinClient, uid: int) -> list[MarketOption]:
    crops = await client.get_planet_market_options(PlanetGreenmarketType.CROP, uid=uid)
    return [MarketOption(label=crop.name, value=str(crop.id)) for crop in crops]


class PlanetMarketState(ui.SessionState):
    account_id: int
    dark_mode: bool
    tab: MarketTab = MarketTab.ASSISTANT
    goods_image_url: str = f"attachment://{GOODS_FILENAME}"
    page: int = 0
    crop: str = ALL_CROPS_VALUE
    shop_category: str = _shop_value(PlanetShopCategory.CLOTHING)
    shop_item: str | None = None
    """Item picked from the search results, takes priority over the category."""
    shop_matches: list[MarketOption] = pydantic.Field(default_factory=list)
    """Results of the last item search."""


class PlanetMarketView(ui.SessionView[PlanetMarketState]):
    kind = "planet_market"
    state_model = PlanetMarketState
    stores_data = True

    def __init__(
        self,
        account: HoyoAccount,
        *,
        dark_mode: bool,
        author: discord.User | discord.Member,
        locale: Locale,
        sid: str | None = None,
        state: PlanetMarketState | None = None,
    ) -> None:
        if state is None:
            state = PlanetMarketState(
                author_id=author.id, account_id=account.id, dark_mode=dark_mode
            )
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.account = account
        self.client = account.client
        self.client.set_lang(locale)
        self.data: MarketData | None = None

    @classmethod
    async def restore(
        cls, sid: str, state: PlanetMarketState, i: Interaction
    ) -> PlanetMarketView | None:
        data = await cls.load_data(i, sid)
        account = await HoyoAccount.get_or_none(id=state.account_id)
        if data is None or account is None:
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
        view.data = DATA_MODELS[state.tab].model_validate(data)
        view.render()
        return view

    async def start(self, i: Interaction) -> None:
        await self.load(i)
        await self.save(i)

    async def load(self, i: Interaction, **changes: Any) -> None:
        """Fetch and show the current tab with the given state changes applied."""
        # Only applied once the fetch succeeds, so the state always matches the shown message
        state = self.state.model_copy(update={"page": 0, **changes})
        attachments: list[discord.File] = []

        if state.tab is MarketTab.ASSISTANT:
            market = await self._fetch_market()
            data = self._parse_market(market)
            state.goods_image_url = f"attachment://{GOODS_FILENAME}"
            if market.goods:
                attachments.append(await self._draw_goods_card(i, market.goods))
        elif state.tab is MarketTab.GREENMARKET:
            data = await self._fetch_greenmarket(state)
        elif state.tab is MarketTab.SHOP:
            data = await self._fetch_shop(state)
        else:
            data = await self._fetch_best_prices(state)

        self.state = state
        self.data = data
        await self.save_data(i, data.model_dump(mode="json"))
        self.render()
        self.message = await i.edit_original_response(view=self, attachments=attachments)
        if attachments:
            self._remember_goods_image_url(self.message)

    def _remember_goods_image_url(self, message: discord.Message) -> None:
        """Use the uploaded image's CDN URL so later edits don't depend on attachment references."""
        for component in message.components:
            if not isinstance(component, discord.components.Container):
                continue
            for child in component.children:
                if isinstance(child, discord.components.MediaGalleryComponent) and child.items:
                    self.state.goods_image_url = child.items[0].media.url
                    return

    async def _fetch_market(self) -> PlanetMarket:
        market = await self.client.get_planet_market(self.account.uid)
        if self.account.collect_market:
            await PlanetCropPrice.record(self.account, market)
        return market

    @staticmethod
    def _parse_market(market: PlanetMarket) -> AssistantData:
        return AssistantData(
            crops=[
                MarketCrop(
                    name=crop.name,
                    icon=crop.icon,
                    price=crop.price,
                    price_multiplier=crop.price_multiplier,
                )
                for crop in market.crops
            ],
            crop_refresh_time=market.crop_countdown.refresh_time,
            has_goods=bool(market.goods),
            goods_refresh_time=market.goods_countdown.refresh_time,
        )

    @staticmethod
    def _parse_listings(
        listings: Sequence[genshin.models.PlanetGreenmarketListing]
        | Sequence[genshin.models.PlanetShopListing],
    ) -> list[MarketListing]:
        return [
            MarketListing(
                name=listing.item.name,
                icon=listing.item.icon,
                price=listing.item.price,
                uid=listing.publisher.uid,
                star_code=listing.star_code,
                is_stale=listing.is_stale,
            )
            for listing in listings
        ]

    async def _draw_goods_card(
        self, i: Interaction, goods: Sequence[genshin.models.PlanetMarketGoods]
    ) -> discord.File:
        return await draw_item_list_card(
            DrawInput(
                dark_mode=self.state.dark_mode,
                locale=draw_locale(self.locale, self.account),
                session=i.client.session,
                filename=GOODS_FILENAME,
                executor=i.client.executor,
                loop=i.client.loop,
            ),
            [
                ItemWithTrailing(icon=item.icon, title=item.name, trailing=f"{item.price:,}")
                for item in goods
            ],
        )

    async def _fetch_greenmarket(self, state: PlanetMarketState) -> BoardData:
        item_id = None if state.crop == ALL_CROPS_VALUE else int(state.crop)
        board, crops = await asyncio.gather(
            self.client.get_planet_greenmarket_board(item_id=item_id, uid=self.account.uid),
            fetch_crop_options(self.client, self.account.uid),
        )
        listings = self._parse_listings(board.listings)
        listings.sort(key=lambda li: (li.is_stale, -li.price, not li.star_code))
        return BoardData(listings=listings, refresh_time=board.refresh_time, filters=crops)

    async def _fetch_best_prices(self, state: PlanetMarketState) -> BestPricesData:
        market, crops = await asyncio.gather(
            self._fetch_market(),
            self.client.get_planet_market_options(PlanetGreenmarketType.CROP, uid=self.account.uid),
        )
        own_prices = {crop.id: crop.price for crop in market.crops if crop.price}
        stats = await PlanetCropPrice.get_stats(self.account, market.player.server)

        prices: dict[str, CropPrices] = {}
        for crop in crops:
            crop_prices = CropPrices(name=crop.name, own=own_prices.get(crop.id))
            if crop.id in stats:
                crop_prices.best, crop_prices.average, crop_prices.players = stats[crop.id]
            prices[str(crop.id)] = crop_prices

        is_sharing = self.account.collect_market and self.account.share_star_code
        offers = (
            await PlanetCropPrice.get_offers(
                self.account, market.player.server, item_id=int(state.crop), amount=OFFERS_AMOUNT
            )
            if is_sharing and state.crop != ALL_CROPS_VALUE
            else []
        )
        return BestPricesData(
            crops=prices,
            offers=[MarketOffer(price=offer.price, star_code=offer.star_code) for offer in offers],
            is_sharing=is_sharing,
            has_star_code=market.star_code.available,
            refresh_time=market.crop_countdown.refresh_time,
        )

    async def _fetch_shop(self, state: PlanetMarketState) -> BoardData:
        if state.shop_item is None:
            category, subcategory_ids = parse_shop_value(state.shop_category)
            requests = [
                self.client.get_planet_shop_board(
                    category, subcategory_id=next(iter(subcategory_ids), None), uid=self.account.uid
                )
            ]
        else:
            category, item_ids = parse_shop_value(state.shop_item)
            requests = [
                self.client.get_planet_shop_board(category, item_id=item_id, uid=self.account.uid)
                for item_id in item_ids
            ]

        filters, boards = await asyncio.gather(self._get_shop_filters(), asyncio.gather(*requests))
        listings = self._parse_listings([li for board in boards for li in board.listings])
        listings.sort(key=lambda li: (li.is_stale, not li.star_code))
        return BoardData(listings=listings, refresh_time=boards[0].refresh_time, filters=filters)

    async def _get_shop_filters(self) -> list[MarketOption]:
        if self.state.tab is MarketTab.SHOP and isinstance(self.data, BoardData):
            return self.data.filters

        filters: list[MarketOption] = []
        for category in await self.client.get_planet_shop_categories(self.account.uid):
            shop_category = PlanetShopCategory(category.id)
            filters.append(MarketOption(label=category.name, value=_shop_value(shop_category)))
            filters.extend(
                MarketOption(
                    label=subcategory.name,
                    value=_shop_value(shop_category, [subcategory.id]),
                    description=category.name,
                )
                for subcategory in category.subcategories
            )
        return filters

    def render(self) -> None:
        self.clear_items()
        if isinstance(self.data, AssistantData):
            self.add_item(ui.DefaultContainer(*self._build_assistant(self.data)))
        elif isinstance(self.data, BoardData):
            self.add_item(ui.DefaultContainer(*self._build_board(self.data)))
        elif isinstance(self.data, BestPricesData):
            self.add_item(ui.DefaultContainer(*self._build_best_prices(self.data)))
        self.add_item(
            ui.ActionRow(
                *(
                    TabButton(tab, self._tab_name(tab), selected=tab is self.state.tab)
                    for tab in MarketTab
                ),
                RefreshButton(),
            )
        )

    def _tab_name(self, tab: MarketTab) -> str:
        if tab is MarketTab.BEST_PRICES:
            return LocaleStr(key=tab.value).translate(self.locale)
        # Some languages have line breaks that only make sense in the website's layout
        return get_market_str(tab.value).translate(self.locale).replace("<br>", " ")

    def _build_assistant(self, data: AssistantData) -> list[ContainerItem]:
        items: list[ContainerItem] = [
            ui.TextDisplay(
                LocaleStr(
                    custom_str="-# {account}\n## {title}\n{refresh}",
                    account=self.account.display,
                    title=get_market_str("my_crop_title"),
                    refresh=_refresh_str(data.crop_refresh_time),
                )
                if data.crops
                else self._empty_section_str("my_crop_title", "crop")
            )
        ]
        items.extend(
            ui.Section(
                ui.TextDisplay(f"### {crop.name}\n{self._crop_price(crop)}"),
                accessory=discord.ui.Thumbnail(crop.icon),
            )
            for crop in data.crops
        )
        if any(not crop.price for crop in data.crops):
            items.append(
                ui.TextDisplay(
                    LocaleStr(custom_str="-# {tip}", tip=get_market_str("price_login_tip"))
                )
            )

        items.append(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))
        if data.has_goods:
            items.extend(
                (
                    ui.TextDisplay(
                        LocaleStr(
                            custom_str="## {title}\n{refresh}",
                            title=get_market_str("my_goods_title"),
                            refresh=_refresh_str(data.goods_refresh_time),
                        )
                    ),
                    discord.ui.MediaGallery(discord.MediaGalleryItem(self.state.goods_image_url)),
                )
            )
        else:
            items.append(ui.TextDisplay(self._empty_section_str("my_goods_title", "goods")))
        return items

    @staticmethod
    def _crop_price(crop: MarketCrop) -> str:
        if crop.price or not crop.price_multiplier:
            return f"{PETIT_PLANET_COIN} **{crop.price:,}**"
        return f"{PETIT_PLANET_COIN} **{crop.price_multiplier - 100:+g}%**"

    @staticmethod
    def _empty_section_str(title_key: str, section: str) -> LocaleStr:
        return LocaleStr(
            custom_str="## {title}\n**{empty_title}**\n{empty_desc}",
            title=get_market_str(title_key),
            empty_title=get_market_str(f"empty_title_{section}"),
            empty_desc=get_market_str(f"empty_desc_{section}"),
        )

    def _build_board(self, data: BoardData) -> list[ContainerItem]:
        pages = list(itertools.batched(data.listings, LISTINGS_PER_PAGE)) or [()]
        listings = pages[self.state.page]
        is_shop = self.state.tab is MarketTab.SHOP

        items: list[ContainerItem] = [
            ui.TextDisplay(
                LocaleStr(
                    custom_str="## {title}\n{refresh}\n-# {sort} · {page}",
                    title=self._tab_name(self.state.tab),
                    refresh=_refresh_str(data.refresh_time),
                    sort=LocaleStr(
                        key="planet_market_star_code_first"
                        if is_shop
                        else "planet_market_highest_price_first"
                    ),
                    page=LocaleStr(
                        key="page_footer", current_page=self.state.page + 1, total_pages=len(pages)
                    ),
                )
            ),
            *(self._build_listing(listing) for listing in listings),
        ]
        if not listings:
            title, description = _get_no_results_text(self.locale)
            items.append(ui.TextDisplay(f"**{title}**\n{description}"))

        items.append(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))
        if copyable := [listing for listing in listings if not listing.is_stale]:
            items.append(ui.ActionRow(CopySelect(copyable)))
        if is_shop:
            items.append(ui.ActionRow(ShopCategorySelect(data.filters, self.state)))
            if self.state.shop_matches:
                items.append(ui.ActionRow(ShopItemSelect(self.state)))
        else:
            items.append(ui.ActionRow(CropSelect(data.filters, self.state.crop)))

        page_buttons: list[ui.Button] = [
            PageButton(-1, disabled=self.state.page == 0),
            PageButton(1, disabled=self.state.page == len(pages) - 1),
        ]
        if is_shop:
            page_buttons.append(ShopSearchButton())
        items.append(ui.ActionRow(*page_buttons))
        if is_shop:
            items.append(ui.TextDisplay(LocaleStr(key="planet_market_wishlist_hint")))
        return items

    def _build_best_prices(self, data: BestPricesData) -> list[ContainerItem]:
        selected = data.crops.get(self.state.crop)
        crops = list(data.crops.values()) if selected is None else [selected]

        items: list[ContainerItem] = [
            ui.TextDisplay(
                LocaleStr(
                    custom_str="## {title}\n{refresh}\n-# {desc}",
                    title=self._tab_name(self.state.tab),
                    refresh=_refresh_str(data.refresh_time),
                    desc=LocaleStr(key="planet_market_best_prices_desc"),
                )
            ),
            *(self._build_crop_prices(crop) for crop in crops),
        ]
        if data.is_sharing and not data.has_star_code:
            items.append(ui.TextDisplay(LocaleStr(key="planet_market_star_code_closed")))

        items.append(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))
        if not data.is_sharing:
            items.extend(
                (
                    ui.TextDisplay(LocaleStr(key="planet_market_share_star_code_desc")),
                    ui.ActionRow(ShareStarCodeButton()),
                )
            )
        elif selected is None:
            items.append(ui.TextDisplay(LocaleStr(key="planet_market_pick_crop")))
        else:
            items.extend(self._build_offers(selected.name, data.offers))

        filters = [MarketOption(label=crop.name, value=value) for value, crop in data.crops.items()]
        items.extend(
            (
                ui.ActionRow(CropSelect(filters, self.state.crop)),
                ui.TextDisplay(LocaleStr(key="planet_market_crop_alerts_hint")),
            )
        )
        return items

    @staticmethod
    def _build_crop_prices(crop: CropPrices) -> ui.TextDisplay:
        def format_price(price: float | None) -> str:
            return "-" if price is None else f"{PETIT_PLANET_COIN} **{price:,.0f}**"

        return ui.TextDisplay(
            LocaleStr(
                custom_str="### {name}\n{prices}",
                name=crop.name,
                prices=LocaleStr(
                    key="planet_market_crop_prices",
                    best=format_price(crop.best),
                    average=format_price(crop.average),
                    own=format_price(crop.own),
                    players=crop.players,
                ),
            )
        )

    @staticmethod
    def _build_offers(crop_name: str, offers: Sequence[MarketOffer]) -> list[ContainerItem]:
        if not offers:
            return [ui.TextDisplay(LocaleStr(key="planet_market_no_offers"))]

        lines = [
            f"{PETIT_PLANET_COIN} **{offer.price:,}** · `{offer.star_code}`" for offer in offers
        ]
        return [
            ui.TextDisplay(
                LocaleStr(
                    custom_str="{offers}\n-# {desc}",
                    offers="\n".join(lines),
                    desc=LocaleStr(key="planet_market_offers_desc"),
                )
            ),
            ui.ActionRow(CopyOfferSelect(crop_name, offers)),
        ]

    def _build_listing(self, listing: MarketListing) -> ui.Section:
        uid_label = get_market_str("uid_label").translate(self.locale)
        lines = [
            f"**{listing.name}** · {PETIT_PLANET_COIN} **{listing.price:,}**",
            f"{uid_label}: `{listing.uid}`",
        ]
        if listing.star_code:
            star_code_label = get_market_str("visit_code_label").translate(self.locale)
            lines.append(f"{star_code_label}: `{listing.star_code}`")
        if listing.is_stale:
            lines.append(f"-# {get_market_str('period_prev').translate(self.locale)}")

        return ui.Section(
            ui.TextDisplay("\n".join(lines)), accessory=discord.ui.Thumbnail(listing.icon)
        )


class TabButton(ui.Button[PlanetMarketView]):
    def __init__(self, tab: MarketTab, label: str, *, selected: bool) -> None:
        super().__init__(
            label=label,
            style=ButtonStyle.blurple if selected else ButtonStyle.secondary,
            disabled=selected,
            custom_id=f"planet_market_tab_{tab.name.lower()}",
        )
        self.tab = tab

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        await self.view.load(i, tab=self.tab)


class RefreshButton(ui.Button[PlanetMarketView]):
    def __init__(self) -> None:
        super().__init__(emoji=REFRESH, custom_id="planet_market_refresh")

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        await self.view.load(i)


class PageButton(ui.Button[PlanetMarketView]):
    def __init__(self, step: int, *, disabled: bool) -> None:
        super().__init__(
            emoji=LEFT if step < 0 else RIGHT,
            style=ButtonStyle.blurple,
            disabled=disabled,
            custom_id="planet_market_prev" if step < 0 else "planet_market_next",
        )
        self.step = step

    async def callback(self, i: Interaction) -> None:
        # render() detaches this button from the view, so grab it first
        view = self.view
        view.state.page += self.step
        view.render()
        await i.response.edit_message(view=view)


class CopySelect(ui.Select[PlanetMarketView]):
    """Replies with nothing but the code, since mobile users can only copy whole messages."""

    def __init__(self, listings: Sequence[MarketListing]) -> None:
        super().__init__(
            placeholder=LocaleStr(
                custom_str="{star_code} / {uid}",
                star_code=get_market_str("copy_visit_code"),
                uid=get_market_str("copy_uid"),
            ),
            options=[
                ui.SelectOption(
                    label=f"{listing.name} · {listing.price:,}",
                    value=str(index),
                    description=LocaleStr(
                        custom_str="{label}: {value}",
                        label=self._get_label(listing),
                        value=listing.star_code or listing.uid,
                    ),
                )
                for index, listing in enumerate(listings)
            ],
            custom_id="planet_market_copy",
        )
        self.listings = listings

    @staticmethod
    def _get_label(listing: MarketListing) -> LocaleStr:
        return get_market_str("visit_code_label" if listing.star_code else "uid_label")

    async def callback(self, i: Interaction) -> None:
        listing = self.listings[int(self.values[0])]
        embed = DefaultEmbed(
            self.view.locale, title=listing.name, description=self._get_label(listing)
        ).set_thumbnail(url=listing.icon)
        await i.response.send_message(
            content=listing.star_code or str(listing.uid), embed=embed, ephemeral=True
        )


class CopyOfferSelect(ui.Select[PlanetMarketView]):
    def __init__(self, crop_name: str, offers: Sequence[MarketOffer]) -> None:
        super().__init__(
            placeholder=get_market_str("copy_visit_code"),
            options=[
                ui.SelectOption(
                    label=f"{crop_name} · {offer.price:,}",
                    value=offer.star_code,
                    description=offer.star_code,
                )
                for offer in offers
            ],
            custom_id="planet_market_copy_offer",
        )

    async def callback(self, i: Interaction) -> None:
        await i.response.send_message(content=self.values[0], ephemeral=True)


class ShareStarCodeButton(ui.Button[PlanetMarketView]):
    def __init__(self) -> None:
        super().__init__(
            label=LocaleStr(key="planet_market_share_star_code"),
            emoji=PUBLISH,
            style=ButtonStyle.green,
            custom_id="planet_market_share_star_code",
        )

    async def callback(self, i: Interaction) -> None:
        await self.set_loading_state(i)
        account = self.view.account
        account.collect_market = True
        account.share_star_code = True
        await account.save(update_fields=("collect_market", "share_star_code"))
        await self.view.load(i)


class CropSelect(ui.Select[PlanetMarketView]):
    def __init__(self, filters: Sequence[MarketOption], current: str) -> None:
        super().__init__(
            options=[
                ui.SelectOption(
                    label=get_market_str("tab_veg"),
                    value=ALL_CROPS_VALUE,
                    default=current == ALL_CROPS_VALUE,
                ),
                *(
                    ui.SelectOption(
                        label=option.label, value=option.value, default=option.value == current
                    )
                    for option in filters
                ),
            ],
            placeholder=get_market_str("filter_btn"),
            custom_id="planet_market_crop",
        )

    async def callback(self, i: Interaction) -> None:
        crop = self.values[0]
        await self.set_loading_state(i)
        await self.view.load(i, crop=crop)


class ShopSelect(ui.PaginatorSelect[PlanetMarketView]):
    def __init__(
        self,
        filters: Sequence[MarketOption],
        current: str | None,
        *,
        placeholder: LocaleStr,
        custom_id: str,
    ) -> None:
        super().__init__(
            options=[
                ui.SelectOption(
                    label=option.label,
                    value=option.value,
                    description=option.description,
                    default=option.value == current,
                )
                for option in filters
            ],
            placeholder=placeholder,
            custom_id=custom_id,
        )
        if current is not None:
            self.set_page_based_on_value(current)
            self.options = self.process_options()

    def get_changes(self, value: str) -> dict[str, Any]:
        """State changes to apply when `value` is picked."""
        raise NotImplementedError

    async def callback(self, i: Interaction) -> None:
        if self.update_page():
            await i.response.edit_message(view=self.view)
            return

        changes = self.get_changes(self.selected_values[0])
        await self.set_loading_state(i)
        await self.view.load(i, **changes)


class ShopCategorySelect(ShopSelect):
    def __init__(self, filters: Sequence[MarketOption], state: PlanetMarketState) -> None:
        super().__init__(
            filters,
            state.shop_category if state.shop_item is None else None,
            placeholder=get_market_str("filter_btn"),
            custom_id="planet_market_shop_category",
        )

    def get_changes(self, value: str) -> dict[str, Any]:
        return {"shop_category": value, "shop_item": None, "shop_matches": []}


class ShopItemSelect(ShopSelect):
    def __init__(self, state: PlanetMarketState) -> None:
        super().__init__(
            state.shop_matches,
            state.shop_item,
            placeholder=get_market_str("search_btn"),
            custom_id="planet_market_shop_item",
        )

    def get_changes(self, value: str) -> dict[str, Any]:
        return {"shop_item": value}


class ShopSearchModal(ui.Modal):
    query: ui.Label[ui.TextInput] = ui.Label(
        text=get_market_str("goods_search_placeholder"), component=ui.TextInput(max_length=100)
    )


class ShopSearchButton(ui.Button[PlanetMarketView]):
    def __init__(self) -> None:
        super().__init__(label=get_market_str("search_btn"), custom_id="planet_market_search")

    async def callback(self, i: Interaction) -> None:
        view = self.view
        modal = ShopSearchModal(title=get_market_str("search_btn"))
        modal.translate(view.locale)
        await i.response.send_modal(modal)
        if await modal.wait():
            return

        await self.set_loading_state(i)
        matches = await search_shop_items(view.client, view.account.uid, modal.query.value)
        if not matches:
            await self.unset_loading_state(i)
            await i.followup.send(embed=get_no_results_embed(view.locale), ephemeral=True)
            return

        await view.load(i, shop_item=matches[0].value, shop_matches=matches)
