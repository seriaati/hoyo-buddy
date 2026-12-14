from __future__ import annotations

import math
from typing import TYPE_CHECKING

from PIL import Image, ImageChops, ImageDraw, ImageEnhance

from hoyo_buddy.draw.drawer import WHITE, Drawer
from hoyo_buddy.enums import Game, Locale
from hoyo_buddy.l10n import LocaleStr

if TYPE_CHECKING:
    from collections.abc import Sequence
    from io import BytesIO

    import genshin

FOLDER = "labyrinth"
DARK = (20, 20, 20)
TAG_COLOR = (30, 30, 30)

# Slot positions come from the Figma frames "Enigma of the Labyrinth" (5092:1206)
# and "Enigma of the Labyrinth (Collection)" (5093:1439)
MAP_XS = (1267, 1989, 2711)
MAP_Y = 90
MAP_W = 650
SLOT_STEP = 176.67
BADGE_Y = 700
ITEM_YS = (960, 1134)
SLOT_SIZE = 150
SLOT_RADIUS = 22
ITEMS_PER_ROW = 12

PAGE_COLS = 10
PAGE_ROWS = 6
PAGE_SIZE = PAGE_COLS * PAGE_ROWS
PAGE_X = 1267
PAGE_Y = 96
PAGE_STEP_X = 212.67
PAGE_STEP_Y = 206
PAGE_SLOT_SIZE = 180
PAGE_SLOT_RADIUS = 24

# The API gives no rank above 50%, it sends a placeholder like 9999 instead
MAX_SHOWN_RANK = 5000


def format_rank(rank: int) -> str:
    """Format a rank in hundredths of a percent, e.g. 1010 -> 10.10%."""
    if rank > MAX_SHOWN_RANK:
        return "50%+"
    return f"{rank / 100:.2f}%"


def sort_collectibles(
    collectibles: Sequence[genshin.models.LabyrinthCollectible],
) -> list[genshin.models.LabyrinthCollectible]:
    """Owned items by count, then the locked ones, in the API's order otherwise."""
    owned = sorted((c for c in collectibles if c.unlocked), key=lambda c: c.count, reverse=True)
    return owned + [c for c in collectibles if not c.unlocked]


def get_page_count(data: genshin.models.LabyrinthSummary) -> int:
    return max(1, math.ceil(len(data.collectibles.list) / PAGE_SIZE))


def _rounded_mask(size: int, radius: int) -> Image.Image:
    # Drawn at 4x and scaled down, since Pillow doesn't antialias rounded rectangles
    big = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(big).rounded_rectangle(
        (0, 0, size * 4 - 1, size * 4 - 1), radius=radius * 4, fill=255
    )
    return big.resize((size, size), Image.Resampling.LANCZOS)


def _dim_locked(icon: Image.Image) -> Image.Image:
    alpha = icon.getchannel("A")
    grey = ImageEnhance.Brightness(icon.convert("L").convert("RGBA")).enhance(0.55)
    grey.putalpha(alpha.point(lambda a: a * 0.6))
    return grey


class _SlotStyle:
    def __init__(
        self, size: int, radius: int, *, icon_inset: tuple[int, int], icon_size: int, font_size: int
    ) -> None:
        self.size = size
        self.mask = _rounded_mask(size, radius)
        self.icon_inset = icon_inset
        self.icon_size = icon_size
        self.font_size = font_size


def _draw_item(
    im: Image.Image,
    item: genshin.models.LabyrinthCollectible,
    style: _SlotStyle,
    position: tuple[int, int],
) -> None:
    """Draw an item's icon with its count tag, clipped to the slot's rounded corners."""
    layer = Image.new("RGBA", (style.size, style.size), (0, 0, 0, 0))
    icon = Drawer.open_static(item.icon, size=(style.icon_size, style.icon_size))
    if not item.unlocked:
        icon = _dim_locked(icon)
    layer.alpha_composite(icon, style.icon_inset)

    drawer = Drawer(ImageDraw.Draw(layer), folder=FOLDER, dark_mode=False, sans=True)
    height = round(style.font_size * 1.4)
    lock = None
    if item.unlocked:
        tbox = drawer.write(
            f"x{item.count}", size=style.font_size, position=(0, 0), style="bold", no_write=True
        )
        width = tbox.width + round(style.font_size * 0.8)
    else:
        lock = drawer.open_asset("lock.png", size=(style.font_size, style.font_size))
        width = lock.width + round(style.font_size * 0.9)

    left, top = style.size - width, style.size - height
    drawer.draw.rounded_rectangle(
        (left, top, style.size, style.size),
        radius=height // 2 - 2,
        fill=TAG_COLOR,
        corners=(True, False, False, False),
    )
    center = (left + width // 2, top + height // 2)
    if lock is None:
        drawer.write(
            f"x{item.count}",
            size=style.font_size,
            position=center,
            style="bold",
            color=WHITE,
            anchor="mm",
        )
    else:
        layer.alpha_composite(lock, (center[0] - lock.width // 2, center[1] - lock.height // 2))

    layer.putalpha(ImageChops.multiply(layer.getchannel("A"), style.mask))
    im.alpha_composite(layer, position)


class _LabyrinthBase:
    def __init__(self, data: genshin.models.LabyrinthSummary, locale: str, uid: int | None) -> None:
        self.data = data
        self.locale = Locale(locale)
        self.uid = uid

    def _mi18n(self, key: str) -> LocaleStr:
        return LocaleStr(key=key, mi18n_game=Game.ZZZ)

    def _write_uid(self, drawer: Drawer) -> None:
        if self.uid is not None:
            drawer.write(
                f"UID: {self.uid}", size=32, position=(3449, 18), style="medium", anchor="rt"
            )


class LabyrinthCard(_LabyrinthBase):
    def _draw_season(self, drawer: Drawer) -> None:
        season = self.data.season
        center_x = 176
        drawer.write(
            LocaleStr(key="season", mi18n_game=Game.ZZZ, num=season.id),
            size=26,
            position=(center_x, 521),
            style="medium",
            color=WHITE,
            emphasis="medium",
            anchor="mm",
            locale=self.locale,
        )
        drawer.write(
            str(season.level),
            size=116,
            position=(center_x, 600),
            style="black_italic",
            color=WHITE,
            anchor="mm",
        )
        drawer.write(
            self._mi18n("maze_level"),
            size=24,
            position=(center_x, 671),
            style="medium",
            color=WHITE,
            emphasis="medium",
            anchor="mm",
            locale=self.locale,
        )

        left, right = 288, 738
        drawer.write(
            self._mi18n("maze_target"),
            size=28,
            position=(left, 517),
            style="medium",
            color=WHITE,
            emphasis="medium",
            anchor="lm",
            locale=self.locale,
        )
        days, seconds = divmod(int(season.time_remaining.total_seconds()), 86400)
        drawer.write(
            LocaleStr(key="days_hours", mi18n_game=Game.ZZZ, day=days, hour=seconds // 3600),
            size=28,
            position=(right, 517),
            style="medium",
            color=WHITE,
            emphasis="medium",
            anchor="rm",
            locale=self.locale,
        )

        tbox = drawer.write(
            LocaleStr(key="maze_phase", mi18n_game=Game.ZZZ, num=season.stage),
            size=60,
            position=(left, 595),
            style="black_italic",
            color=WHITE,
            anchor="lm",
            locale=self.locale,
        )
        quests = f"{season.quests.current}/{season.quests.total}"
        qbox = drawer.write(quests, size=28, position=(0, 0), style="bold_italic", no_write=True)
        pill_left, pill_width, pill_height = tbox.right + 20, qbox.width + 36, 44
        drawer.draw.rounded_rectangle(
            (pill_left, 595 - pill_height // 2, pill_left + pill_width, 595 + pill_height // 2),
            radius=pill_height // 2,
            fill=WHITE,
        )
        drawer.write(
            quests,
            size=28,
            position=(pill_left + pill_width // 2, 595),
            style="bold_italic",
            color=DARK,
            anchor="mm",
        )

        drawer.write(
            self._mi18n("maze_coins_progress"),
            size=28,
            position=(left, 650),
            style="medium",
            color=WHITE,
            emphasis="medium",
            anchor="lm",
            locale=self.locale,
        )
        coins = season.coins
        drawer.write(
            f"{coins.current}/{coins.total}",
            size=32,
            position=(right, 650),
            style="bold",
            color=WHITE,
            anchor="rm",
        )
        drawer.draw.rounded_rectangle((left, 680, right, 692), radius=6, fill=(90, 90, 90))
        progress = min(coins.current / coins.total, 1) if coins.total else 0
        if progress:
            drawer.draw.rounded_rectangle(
                (left, 680, left + round((right - left) * progress), 692), radius=6, fill=WHITE
            )

    def _draw_overview(self, drawer: Drawer) -> None:
        drawer.write(
            self._mi18n("maze_total_coins"),
            size=44,
            position=(60, 772),
            style="medium",
            locale=self.locale,
        )
        if self.data.show_percent:
            drawer.write(
                format_rank(self.data.max_rank),
                size=48,
                position=(163.5, 885.5),
                style="bold_italic",
                anchor="mm",
            )
        drawer.write(self.data.total_extracted, size=160, position=(93, 894), style="black_italic")

        rows = (
            ("maze_gains", self.data.z_rank_valuables),
            ("maze_million_escape", self.data.million_evacuations),
            (
                "maze_weekly_target",
                "?/?"
                if self.data.weekly_commissions is None
                else f"{self.data.weekly_commissions.current}/{self.data.weekly_commissions.total}",
            ),
        )
        for index, (key, value) in enumerate(rows):
            baseline = 1150 + index * 60
            tbox = drawer.write(value, size=52, position=(770, baseline), style="bold", anchor="rs")
            # Some labels are long, e.g. "Z-Rank Valuables Acquisition Count"
            drawer.write(
                self._mi18n(key),
                size=40,
                position=(60, baseline),
                style="medium",
                anchor="ls",
                locale=self.locale,
                max_width=tbox.left - 60 - 24,
                dynamic_fontsize=True,
            )

    def _draw_map(self, drawer: Drawer, map_: genshin.models.LabyrinthMap, x: int) -> None:
        if map_.show_percent:
            drawer.write(
                format_rank(map_.max_rank),
                size=44,
                position=(x + 139.5, MAP_Y + 81.5),
                style="bold_italic",
                anchor="mm",
            )
        drawer.write(
            map_.name,
            size=56,
            position=(x + 36, MAP_Y + 152),
            style="bold",
            color=WHITE,
            max_width=MAP_W - 72,
            max_lines=2,
        )

        rate = f"{map_.evacuation_rate / 100:.2f}%" if map_.challenged else "—"
        rows = (("maze_success_rate", rate), ("maze_highest_scores", map_.max_extracted))
        for (key, value), baseline in zip(rows, (MAP_Y + 364, MAP_Y + 442), strict=True):
            tbox = drawer.write(
                value,
                size=68,
                position=(x + MAP_W - 36, baseline),
                style="black_italic",
                color=WHITE,
                emphasis="high" if value != "—" else "low",
                anchor="rs",
            )
            drawer.write(
                self._mi18n(key),
                size=36,
                position=(x + 36, baseline),
                style="medium",
                color=WHITE,
                emphasis="medium",
                anchor="ls",
                locale=self.locale,
                max_width=tbox.left - x - 36 - 24,
                dynamic_fontsize=True,
            )

    def _write_section_title(self, drawer: Drawer, key: str, progress: str, y: int) -> None:
        tbox = drawer.write(
            self._mi18n(key),
            size=44,
            position=(1268, y),
            style="medium",
            anchor="lm",
            locale=self.locale,
        )
        drawer.write(progress, size=44, position=(tbox.right + 14, y), style="bold", anchor="lm")

    def _draw_collection(self, im: Image.Image, drawer: Drawer) -> None:
        badges = self.data.badges
        self._write_section_title(drawer, "maze_medals", f"{badges.unlocked}/{badges.total}", 654)
        unlocked_badges = [badge for badge in badges.list if badge.unlocked]
        for index, badge in enumerate(unlocked_badges[:4]):
            icon = drawer.open_static(badge.icon, size=(138, 138))
            im.alpha_composite(icon, (round(1267 + index * SLOT_STEP) + 6, BADGE_Y + 6))

        collectibles = self.data.collectibles
        self._write_section_title(
            drawer, "maze_data_collection", f"{collectibles.unlocked}/{collectibles.total}", 914
        )
        owned = [c for c in sort_collectibles(collectibles.list) if c.unlocked]
        slot_count = ITEMS_PER_ROW * len(ITEM_YS)
        # The last slot says how many more there are when they don't all fit
        shown = owned if len(owned) <= slot_count else owned[: slot_count - 1]

        style = _SlotStyle(SLOT_SIZE, SLOT_RADIUS, icon_inset=(10, 6), icon_size=130, font_size=24)
        for index, item in enumerate(shown):
            row, col = divmod(index, ITEMS_PER_ROW)
            _draw_item(im, item, style, (round(1267 + col * SLOT_STEP), ITEM_YS[row]))

        if len(shown) < len(owned):
            x = round(1267 + (ITEMS_PER_ROW - 1) * SLOT_STEP) + SLOT_SIZE // 2
            drawer.write(
                f"+{len(owned) - len(shown)}",
                size=40,
                position=(x, ITEM_YS[-1] + SLOT_SIZE // 2),
                style="black_italic",
                color=WHITE,
                anchor="mm",
            )

    def draw(self) -> BytesIO:
        im = Drawer.open_image(f"hoyo-buddy-assets/assets/{FOLDER}/background.png")
        drawer = Drawer(
            ImageDraw.Draw(im), folder=FOLDER, dark_mode=False, locale=self.locale, sans=True
        )

        self._write_uid(drawer)
        self._draw_season(drawer)
        self._draw_overview(drawer)
        maps = [map_ for map_ in self.data.maps if map_.hard_unlocked]
        for map_, x in zip(maps, MAP_XS, strict=False):
            self._draw_map(drawer, map_, x)
        self._draw_collection(im, drawer)

        return Drawer.save_image(im)


class LabyrinthCollectionCard(_LabyrinthBase):
    def __init__(
        self, data: genshin.models.LabyrinthSummary, locale: str, uid: int | None, *, page: int
    ) -> None:
        super().__init__(data, locale, uid)
        self.page = page

    def _write_fraction(
        self, drawer: Drawer, current: int, total: int, *, size: int, baseline: int
    ) -> None:
        tbox = drawer.write(
            str(current), size=size, position=(60, baseline), style="black_italic", anchor="ls"
        )
        drawer.write(
            f"/{total}",
            size=round(size * 0.55),
            position=(tbox.right + 6, baseline),
            style="bold",
            anchor="ls",
        )

    def draw(self) -> BytesIO:
        im = Drawer.open_image(f"hoyo-buddy-assets/assets/{FOLDER}/collection.png")
        drawer = Drawer(
            ImageDraw.Draw(im), folder=FOLDER, dark_mode=False, locale=self.locale, sans=True
        )
        self._write_uid(drawer)

        collectibles = self.data.collectibles
        drawer.write(
            self._mi18n("maze_data_collection"),
            size=44,
            position=(60, 534),
            style="medium",
            anchor="lm",
            locale=self.locale,
        )
        self._write_fraction(
            drawer, collectibles.unlocked, collectibles.total, size=160, baseline=700
        )
        drawer.write(
            LocaleStr(key="gacha_view_page_field_label"),
            size=44,
            position=(60, 830),
            style="medium",
            anchor="lm",
            locale=self.locale,
        )
        self._write_fraction(
            drawer, self.page + 1, get_page_count(self.data), size=88, baseline=938
        )

        items = sort_collectibles(collectibles.list)[
            self.page * PAGE_SIZE : (self.page + 1) * PAGE_SIZE
        ]
        style = _SlotStyle(
            PAGE_SLOT_SIZE, PAGE_SLOT_RADIUS, icon_inset=(12, 8), icon_size=156, font_size=26
        )
        for index, item in enumerate(items):
            row, col = divmod(index, PAGE_COLS)
            position = (round(PAGE_X + col * PAGE_STEP_X), PAGE_Y + row * PAGE_STEP_Y)
            _draw_item(im, item, style, position)

        return Drawer.save_image(im)
