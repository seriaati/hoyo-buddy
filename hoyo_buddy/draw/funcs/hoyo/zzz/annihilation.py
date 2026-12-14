from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from PIL import ImageDraw

from hoyo_buddy.draw.drawer import WHITE, Drawer
from hoyo_buddy.enums import Game, Locale
from hoyo_buddy.l10n import LocaleStr

if TYPE_CHECKING:
    from io import BytesIO

    import genshin
    from PIL import Image

# The background is the Deadly Assault layout exported at 2000px wide instead of 2526px,
# so the Deadly Assault assets are resized by this factor
SCALE = 2000 / 2526

ROW_X = 1040
ROW_YS = (48, 434, 819)
TEXT_X = 306
AGENT_XS = (306, 461, 615)
AGENT_Y = 215
AGENT_SIZE = 126


def _px(value: float) -> int:
    return round(value * SCALE)


def _format_duration(duration: datetime.timedelta | None) -> str:
    # None when the boss hasn't been challenged
    if duration is None:
        return "--:--"
    minutes, seconds = divmod(int(duration.total_seconds()), 60)
    return f"{minutes:02d}:{seconds:02d}"


class AnnihilationCard:
    def __init__(
        self, data: genshin.models.AnnihilationSimulacrum, locale: str, uid: int | None = None
    ) -> None:
        self.data = data
        self.locale = Locale(locale)
        self.uid = uid

        self.text_color = (20, 20, 20)
        self.pill_color = (35, 35, 35)

    def _draw_rank_pill(self, drawer: Drawer, rank: int, *, left: int, center_y: int) -> None:
        text = f"{rank / 100}%"
        tbox = drawer.write(text, position=(0, 0), size=30, style="bold_italic", no_write=True)
        width, height = tbox.width + 44, 50
        top = center_y - height // 2
        drawer.draw.rounded_rectangle(
            (left, top, left + width, top + height), radius=height // 2, fill=self.pill_color
        )
        drawer.write(
            text,
            position=(left + width // 2, center_y),
            color=WHITE,
            style="bold_italic",
            size=30,
            anchor="mm",
        )

    def _draw_agents(
        self,
        im: Image.Image,
        drawer: Drawer,
        challenge: genshin.models.AnnihilationSimulacrumChallenge,
        start_y: int,
    ) -> None:
        agent_mask = drawer.open_asset(
            "agent_mask.png", folder="assault", size=(AGENT_SIZE, AGENT_SIZE)
        )
        flair = drawer.open_asset("rank_flair.png", folder="assault", size=(_px(39), _px(38)))

        for agent, x_offset in zip(challenge.agents, AGENT_XS, strict=False):
            x, y = ROW_X + x_offset, start_y + AGENT_Y
            icon = drawer.open_static(agent.icon)
            icon = drawer.resize_crop(icon, (AGENT_SIZE, AGENT_SIZE))
            icon = drawer.mask_image_with_image(icon, agent_mask)
            im.alpha_composite(icon, (x, y))

            flair_x = x + AGENT_SIZE - flair.width
            im.alpha_composite(flair, (flair_x, y))
            element_icon = drawer.open_asset(
                f"{agent.element.name.title()}.png", folder="shiyu", size=(22, 22), mask_color=WHITE
            )
            im.alpha_composite(
                element_icon,
                (
                    flair_x + (flair.width - element_icon.width) // 2,
                    y + (flair.height - element_icon.height) // 2,
                ),
            )

    def _draw_challenge(
        self,
        im: Image.Image,
        drawer: Drawer,
        challenge: genshin.models.AnnihilationSimulacrumChallenge,
        start_y: int,
    ) -> None:
        monster_mask = drawer.open_asset("monster_mask.png", folder="assault", size=(266, 326))
        boss_icon = drawer.open_static(challenge.boss.icon)
        boss_icon = drawer.resize_crop(boss_icon, monster_mask.size)
        boss_icon = drawer.mask_image_with_image(boss_icon, monster_mask)
        im.alpha_composite(boss_icon, (ROW_X, start_y + 15))

        medal = drawer.open_static(challenge.boss.medal.icon, size=(102, 99))
        im.alpha_composite(medal, (ROW_X + 4, start_y + 234))

        text_x = ROW_X + TEXT_X
        drawer.write(
            challenge.boss.name,
            position=(text_x, start_y + 40),
            color=self.text_color,
            style="bold",
            size=55,
            max_width=620,
            dynamic_fontsize=True,
            anchor="lm",
            locale=self.locale,
        )

        tbox = drawer.write(
            _format_duration(challenge.duration),
            position=(text_x, start_y + 83),
            color=self.text_color,
            style="black_italic",
            size=76,
        )

        star = drawer.open_asset("star_1.png", folder="assault", size=(46, 46))
        star_x = tbox.right + 28
        star_y = tbox.top + (tbox.height - star.height) // 2
        for _ in range(challenge.star):
            im.alpha_composite(star, (star_x, star_y))
            star_x += star.width + 6

        self._draw_rank_pill(
            drawer, challenge.rank, left=star_x + 18, center_y=tbox.top + tbox.height // 2
        )
        self._draw_agents(im, drawer, challenge, start_y)

    def _draw_summary(self, im: Image.Image, drawer: Drawer) -> None:
        data = self.data
        if data.start_time is not None and data.end_time is not None:
            drawer.write(
                LocaleStr(key="shiyu_relevant_season"),
                position=(72, 470),
                color=self.text_color,
                style="medium_italic",
                size=43,
                locale=self.locale,
            )
            drawer.write(
                f"{data.start_time.strftime('%m/%d/%y')} ~ {data.end_time.strftime('%m/%d/%y')}",
                position=(72, 537),
                color=self.text_color,
                style="bold_italic",
                size=49,
            )

        drawer.write(
            LocaleStr(key="total_clearance_time", mi18n_game=Game.ZZZ),
            position=(87, 962),
            color=self.text_color,
            style="medium_italic",
            size=43,
            locale=self.locale,
        )
        total = sum(
            (c.duration for c in data.challenges if c.duration is not None), datetime.timedelta()
        )
        tbox = drawer.write(
            _format_duration(total),
            position=(87, 1016),
            color=self.text_color,
            style="black_italic",
            size=127,
        )

        big_star = drawer.open_asset("big_star.png", folder="assault", size=(_px(113), _px(113)))
        im.alpha_composite(big_star, (tbox.right + 34, 1056))
        drawer.write(
            f"x{sum(c.star for c in data.challenges)}",
            position=(tbox.right + 137, 1083),
            color=self.text_color,
            style="bold_italic",
            size=54,
        )

    def draw(self) -> BytesIO:
        im = Drawer.open_image("hoyo-buddy-assets/assets/annihilation/background.png")
        drawer = Drawer(ImageDraw.Draw(im), folder="annihilation", dark_mode=False, sans=True)

        if self.uid is not None:
            drawer.write(
                f"UID: {self.uid}",
                position=(1990, 12),
                color=self.text_color,
                style="bold_italic",
                size=32,
                anchor="rt",
            )

        self._draw_summary(im, drawer)
        for challenge, start_y in zip(self.data.challenges, ROW_YS, strict=False):
            self._draw_challenge(im, drawer, challenge, start_y)

        return Drawer.save_image(im)
