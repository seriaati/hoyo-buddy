from __future__ import annotations

import functools
import io
import itertools
import math
import pathlib
from collections import OrderedDict
from typing import TYPE_CHECKING, Literal, NamedTuple

import numpy as np
from fontTools.ttLib import TTFont
from loguru import logger

# ruff:ignore[import-private-name]
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageSequence, _webp

from hoyo_buddy.cache import image_cache
from hoyo_buddy.constants import (
    ANIMATED_CARD_METHOD,
    ANIMATED_CARD_QUALITY,
    ANIMATED_CARD_SCALE,
    ANIMATED_TEAM_CARD_FPS,
    ANIMATED_TEAM_CARD_MAX_DURATION,
    DC_MAX_FILESIZE,
)
from hoyo_buddy.enums import Locale
from hoyo_buddy.l10n import translator
from hoyo_buddy.models import TopPadding
from hoyo_buddy.utils import get_static_img_path

from .fallback_font import FallbackFont
from .fonts import *  # ruff:ignore[undefined-local-with-import-star]

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence

    from hoyo_buddy.l10n import LocaleStr
    from hoyo_buddy.models import DynamicBKInput
    from hoyo_buddy.types import FontStyle

__all__ = ("AnimatedArea", "Drawer")

BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
TRANSPARENT = (0, 0, 0, 0)
EMPHASIS_OPACITY: dict[str, float] = {"high": 1.0, "medium": 0.6, "low": 0.37}
MIN_DYNAMIC_FONTSIZE = 10

# Material design colors
LIGHT_SURFACE = (252, 248, 253)
LIGHT_ON_SURFACE = (27, 27, 31)
LIGHT_ON_SURFACE_CONTAINER_HIGHEST = (70, 70, 79)

DARK_SURFACE = (19, 19, 22)
DARK_ON_SURFACE = (200, 197, 202)
DARK_ON_SURFACE_CONTAINER_HIGHEST = (199, 197, 208)


class _ResizedImageCache:
    """Per-process in-memory cache of decoded + resized images, keyed by (path, size).

    Decoding a PNG and running a LANCZOS resize costs ~45 ms per icon; since game
    rosters are fixed and shared across users, caching the resized result lets warm
    renders skip both. Bounded by total pixel bytes so large images can't blow up RAM.
    """

    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._nbytes = 0
        self._cache: OrderedDict[tuple[str, tuple[int, int] | None], Image.Image] = OrderedDict()

    @staticmethod
    def _img_nbytes(image: Image.Image) -> int:
        return image.width * image.height * 4

    def get(self, key: tuple[str, tuple[int, int] | None]) -> Image.Image | None:
        image = self._cache.get(key)
        if image is not None:
            self._cache.move_to_end(key)
        return image

    def put(self, key: tuple[str, tuple[int, int] | None], image: Image.Image) -> None:
        if key in self._cache:
            return
        nbytes = self._img_nbytes(image)
        if nbytes > self._max_bytes:
            return
        self._cache[key] = image
        self._nbytes += nbytes
        while self._nbytes > self._max_bytes:
            _, evicted = self._cache.popitem(last=False)
            self._nbytes -= self._img_nbytes(evicted)


_resized_cache = _ResizedImageCache(max_bytes=128 * 1024 * 1024)


@functools.lru_cache(maxsize=128)
def _load_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


@functools.cache
def _font_codepoints(path: str) -> frozenset[int]:
    with TTFont(path) as font:
        return frozenset(itertools.chain.from_iterable(t.cmap for t in font["cmap"].tables))


class TextBBox(NamedTuple):
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def size(self) -> tuple[int, int]:
        return self.width, self.height


class AnimatedArea(NamedTuple):
    """An animated image on a card, see Drawer.draw_animated_areas."""

    path: pathlib.Path
    """Path of the animated WEBP, already scaled and cropped to the art area."""
    offset: tuple[int, int]
    """The animation's uncropped top-left in the art area."""
    pos: tuple[int, int] = (0, 0)
    """The art area's top-left on the card."""
    mask: Image.Image | None = None
    """The art area's mask, its alpha is applied to every frame."""


def _webp_duration(path: pathlib.Path) -> int:
    """Total duration of an animated WEBP in ms, read from its frame headers without decoding."""
    data = path.read_bytes()
    total, pos = 0, 12  # After the RIFF header
    while pos + 8 <= len(data):
        size = int.from_bytes(data[pos + 4 : pos + 8], "little")
        if data[pos : pos + 4] == b"ANMF":
            # The frame's duration follows its position and size
            total += int.from_bytes(data[pos + 20 : pos + 23], "little")
        pos += 8 + size + (size & 1)
    return total


class Drawer:
    def __init__(
        self,
        draw: ImageDraw.ImageDraw,
        *,
        folder: str,
        dark_mode: bool,
        locale: Locale = Locale.american_english,
        sans: bool | None = None,
        font_mapping: FontMapping | None = None,
    ) -> None:
        self.draw = draw
        self.folder = folder
        self.dark_mode = dark_mode
        self.locale = locale
        self.sans = sans
        self.font_mapping = font_mapping

    @classmethod
    def calc_dynamic_fontsize(
        cls, text: str, max_width: int, max_size: int, font: ImageFont.FreeTypeFont
    ) -> int:
        size = max_size
        while size > MIN_DYNAMIC_FONTSIZE and font.getlength(text) > max_width:
            size -= 1
            font = font.font_variant(size=size)
        return size

    @classmethod
    def blend_color(
        cls, foreground: tuple[int, int, int], background: tuple[int, int, int], opactity: float
    ) -> tuple[int, int, int]:
        opactity = 1 - opactity
        return (
            round((1 - opactity) * foreground[0] + opactity * background[0]),
            round((1 - opactity) * foreground[1] + opactity * background[1]),
            round((1 - opactity) * foreground[2] + opactity * background[2]),
        )

    @staticmethod
    def resize_crop(
        image: Image.Image, size: tuple[int, int], *, zoom: float = 1.0, focus_x: float = 50
    ) -> Image.Image:
        """Resize an image without changing its aspect ratio.

        Args:
            image: The image.
            size: The size to cover and crop to.
            zoom: Zoom on top of covering the size.
            focus_x: Horizontal position of the crop in percent, 0 keeps the left edge.
        """
        # Calculate the target height to maintain the aspect ratio
        width, height = image.size
        ratio = min(width / size[0], height / size[1])

        # Calculate the new size and left/top coordinates for cropping
        new_width = round(width / (ratio * zoom))
        new_height = round(height / (ratio * zoom))
        left = round((new_width - size[0]) * focus_x / 100)
        top = round((new_height - size[1]) / 2)
        right = round(left + size[0])
        bottom = round(top + size[1])

        image = image.resize((new_width, new_height), resample=Image.Resampling.LANCZOS)
        return image.crop((left, top, right, bottom))

    @staticmethod
    def ratio_resize(
        image: Image.Image, *, width: int | None = None, height: int | None = None
    ) -> Image.Image:
        """Resize an image to a targeted width/height while maintaining the aspect ratio."""
        if width is not None and height is not None:
            msg = "Can't provide both width and height"
            raise ValueError(msg)

        if width is not None:
            im_height = round(image.height * (width / image.width))
            im_width = width
        elif height is not None:
            im_width = round(image.width * (height / image.height))
            im_height = height
        else:
            msg = "Either width or height must be provided"
            raise ValueError(msg)

        return image.resize((im_width, im_height), resample=Image.Resampling.LANCZOS)

    @staticmethod
    def top_crop(image: Image.Image, height: int, *, top_offset: int = 0) -> Image.Image:
        """Crop an image from the top."""
        left = 0
        top = top_offset
        right = image.width
        bottom = top + height
        return image.crop((left, top, right, bottom))

    @staticmethod
    def middle_crop(image: Image.Image, size: tuple[int, int]) -> Image.Image:
        """Crop an image from the center."""
        width, height = image.size
        left = width // 2 - size[0] // 2
        top = height // 2 - size[1] // 2
        right = left + size[0]
        bottom = top + size[1]

        return image.crop((left, top, right, bottom))

    @staticmethod
    def hex_to_rgb(hex_color_code: str) -> tuple[int, int, int]:
        hex_color_code = hex_color_code.lstrip("#")
        return tuple(int(hex_color_code[i : i + 2], 16) for i in (0, 2, 4))  # pyright: ignore [reportReturnType]

    @staticmethod
    def apply_color_opacity(
        color: tuple[int, int, int], opacity: float
    ) -> tuple[int, int, int, int]:
        return (*color, round(255 * opacity))

    @staticmethod
    def draw_dynamic_background(input_: DynamicBKInput) -> tuple[Image.Image, int]:
        """Draw a dynamic background with a variable number of cards."""
        card_num = input_.card_num

        # Determine the maximum number of cards
        if card_num == 1:
            max_card_num = 1
        elif card_num % 2 == 0:
            max_card_num = max(i for i in range(1, card_num) if card_num % i == 0)
        else:
            max_card_num = max(i for i in range(1, card_num) if (card_num - (i - 1)) % i == 0)
        max_card_num = input_.max_card_num or min(max_card_num, 8)

        # Calculate the number of columns
        cols = (
            card_num // max_card_num + 1
            if card_num % max_card_num != 0
            else card_num // max_card_num
        )

        # Calculate the width and height of the image
        width = (
            input_.left_padding
            + input_.right_padding
            + input_.card_width * cols
            + input_.card_x_padding * (cols - 1)
        )
        height = (
            (
                input_.top_padding.with_title
                if input_.draw_title
                else input_.top_padding.without_title
            )
            if isinstance(input_.top_padding, TopPadding)
            else input_.top_padding
        )
        height += (
            input_.bottom_padding
            + input_.card_height * max_card_num
            + input_.card_y_padding * (max_card_num - 1)
        )

        # Create a new image with the calculated dimensions and background color
        im = Image.new("RGBA", (width, height), input_.background_color)

        return im, max_card_num

    @classmethod
    def mask_image_with_color(
        cls, image: Image.Image, color: tuple[int, int, int], *, opacity: float = 1.0
    ) -> Image.Image:
        if opacity != 1.0:  # ruff:ignore[float-equality-comparison]
            mask = Image.new("RGBA", image.size, cls.apply_color_opacity(color, opacity))
            return ImageChops.multiply(image, mask)
        colored_image = Image.new("RGBA", image.size, color)
        colored_image.putalpha(image.getchannel("A"))
        return colored_image

    @staticmethod
    def wrap_text(
        text: str, *, max_width: int, max_lines: int, font: ImageFont.FreeTypeFont, locale: Locale
    ) -> str:
        def truncate_line(line: str, width: int, ellipsis: str = "...") -> str:
            if font.getlength(line) <= width:
                return line

            ellipsis_width = font.getlength(ellipsis)
            available_width = width - ellipsis_width

            for i in range(len(line), 0, -1):
                if font.getlength(line[:i]) <= available_width:
                    return line[:i] + ellipsis

            return ellipsis

        if max_lines == 1:
            return truncate_line(text, max_width)

        if locale in {Locale.chinese, Locale.japanese, Locale.korean, Locale.taiwan_chinese}:
            words = list(text)
            space_char = ""
        else:
            words = text.split()
            space_char = " "

        result: list[str] = []
        current_line = ""

        for word in words:
            test_line = word if not current_line else current_line + space_char + word
            is_last_line = len(result) == max_lines - 1

            if font.getlength(test_line) <= max_width:
                current_line = test_line
            else:
                if current_line:
                    if is_last_line:
                        result.append(truncate_line(test_line, max_width))
                    else:
                        result.append(current_line)
                        current_line = word
                else:
                    result.append(truncate_line(word, max_width))

            if len(result) == max_lines:
                break

        if current_line and len(result) < max_lines:
            result.append(truncate_line(current_line, max_width))

        if len(result) > max_lines:
            result = result[:max_lines]
            result[-1] = truncate_line(result[-1], max_width)

        return "\n".join(result)

    def _get_text_color(
        self, color: tuple[int, int, int] | None, emphasis: Literal["high", "medium", "low"]
    ) -> tuple[int, int, int, int]:
        if color is not None:
            return self.apply_color_opacity(color, EMPHASIS_OPACITY[emphasis])

        return self.apply_color_opacity(
            WHITE if self.dark_mode else BLACK, EMPHASIS_OPACITY[emphasis]
        )

    def get_font(
        self,
        size: int,
        style: FontStyle,
        *,
        locale: Locale | None = None,
        sans: bool = False,
        gothic: bool = False,
    ) -> ImageFont.FreeTypeFont:
        sans = self.sans or sans
        locale = locale or self.locale

        if sans and gothic:
            msg = "Cannot use sans and gothic fonts at the same time"
            raise ValueError(msg)

        if self.font_mapping is not None:
            mapping = self.font_mapping
        elif sans:
            mapping = SANS_FONT_MAPPING
        elif gothic:
            mapping = GOTHIC_FONT_MAPPING
        else:
            mapping = DEFAULT_FONT_MAPPING

        font_map = self.find_font_mapping(locale, mapping)

        if font_map is None:
            font_map = self.find_font_mapping(locale, DEFAULT_FONT_MAPPING)

        if font_map is None:
            msg = f"Unable to find font mapping for locale={locale}, sans={sans}, gothic={gothic}"
            raise ValueError(msg)

        if style.startswith("black") and style not in font_map:
            # Can't find black variant, use bold instead
            style = style.replace("black", "bold")  # pyright: ignore [reportAssignmentType]
        if style.endswith("_italic") and style not in font_map:
            # Can't find italic variant, use regular instead
            style = style.replace("_italic", "")  # pyright: ignore [reportAssignmentType]

        return _load_font(font_map[style], size)

    def find_font_mapping(
        self, locale: Locale, mapping: FontMapping
    ) -> dict[FontStyle, str] | None:
        font_map = None
        for locales, font_map_ in mapping.items():
            if (isinstance(locales, tuple) and locale in locales) or locale == locales:
                font_map = font_map_
                break
        return font_map

    def get_font_for_text(
        self,
        text: str,
        size: int,
        style: FontStyle,
        *,
        fallback_locale: Locale | None = None,
        sans: bool = False,
        gothic: bool = False,
    ) -> ImageFont.FreeTypeFont:
        """Get the appropriate font based on the text content.

        Automatically detects the script/language from the text and returns
        the appropriate font. If no specific script is detected, uses the
        fallback_locale or self.locale.

        Args:
            text: The text to analyze for font selection
            size: Font size
            style: Font style (regular, bold, etc.)
            fallback_locale: Locale to use if text doesn't contain specific scripts
            sans: Whether to use sans-serif fonts
            gothic: Whether to use gothic fonts

        Returns:
            The appropriate font for the text
        """
        detected_locale = self.detect_locale_from_text(text)
        target_locale = detected_locale or fallback_locale or self.locale
        return self.get_font(size, style, locale=target_locale, sans=sans, gothic=gothic)

    @staticmethod
    def open_image(
        file_path: pathlib.Path | str,
        size: tuple[int, int] | None = None,
        mask_color: tuple[int, int, int] | None = None,
        opacity: float = 1.0,
    ) -> Image.Image:
        cache_key = (str(file_path), size)
        cached = _resized_cache.get(cache_key)
        if cached is not None:
            image = cached.copy()
        else:
            image = None
            if image_cache is not None:
                image = image_cache.get(str(file_path))

            if image is None:
                try:
                    image = Image.open(file_path)
                    if image.mode != "RGBA":
                        image = image.convert("RGBA")
                except FileNotFoundError:
                    if "iili.io" in str(file_path):
                        logger.warning(f"File not found: {file_path}")
                    else:
                        logger.error(f"File not found: {file_path}")
                    image = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
                else:
                    if image_cache is not None:
                        image_cache.set_background(str(file_path), image)

            if size is not None and image.size != size:
                image = image.resize(size, Image.Resampling.LANCZOS)

            _resized_cache.put(cache_key, image)
            image = image.copy()

        if mask_color:
            image = Drawer.mask_image_with_color(image, mask_color, opacity=opacity)
        elif opacity < 1.0:
            data = np.array(image)

            black_pixels = (data[:, :, 0] < 10) & (data[:, :, 1] < 10) & (data[:, :, 2] < 10)
            data[black_pixels] = [0, 0, 0, 0]

            non_transparent = data[:, :, 3] > 0
            data[non_transparent, 3] = (data[non_transparent, 3] * opacity).astype(np.uint8)

            image = Image.fromarray(data)

        return image

    @staticmethod
    def detect_locale_from_text(
        text: str, *, return_english_for_latin: bool = True
    ) -> Locale | None:
        """Detect the appropriate locale based on the text's character composition.

        Args:
            text: The text to analyze
            return_english_for_latin: If True, returns Locale.american_english for Latin-only text.
                                     If False, returns None for Latin text (uses fallback locale).

        Returns:
            The most appropriate locale for font selection, or None if text contains only
            common characters and return_english_for_latin is False.
        """
        if not text:
            return None

        # Unicode ranges for different scripts
        char_counts = {
            "arabic": 0,
            "chinese_simplified": 0,
            "chinese_traditional": 0,
            "japanese_hiragana": 0,
            "japanese_katakana": 0,
            "japanese_kanji": 0,
            "korean": 0,
            "thai": 0,
            "cyrillic": 0,
            "latin": 0,
        }

        for char in text:
            code = ord(char)

            # Arabic (0600-06FF, 0750-077F, 08A0-08FF, FB50-FDFF, FE70-FEFF)
            if (
                0x0600 <= code <= 0x06FF
                or 0x0750 <= code <= 0x077F
                or 0x08A0 <= code <= 0x08FF
                or 0xFB50 <= code <= 0xFDFF
                or 0xFE70 <= code <= 0xFEFF
            ):
                char_counts["arabic"] += 1

            # Korean Hangul (AC00-D7AF)
            elif 0xAC00 <= code <= 0xD7AF:
                char_counts["korean"] += 1

            # Japanese Hiragana (3040-309F)
            elif 0x3040 <= code <= 0x309F:
                char_counts["japanese_hiragana"] += 1

            # Japanese Katakana (30A0-30FF)
            elif 0x30A0 <= code <= 0x30FF:
                char_counts["japanese_katakana"] += 1

            # Thai (0E00-0E7F)
            elif 0x0E00 <= code <= 0x0E7F:
                char_counts["thai"] += 1

            # Cyrillic (0400-04FF)
            elif 0x0400 <= code <= 0x04FF:
                char_counts["cyrillic"] += 1

            # CJK Unified Ideographs (4E00-9FFF)
            elif 0x4E00 <= code <= 0x9FFF:
                # This range is shared by Chinese and Japanese
                # We'll count it separately and decide later based on kana presence
                char_counts["japanese_kanji"] += 1
                char_counts["chinese_simplified"] += 1
                char_counts["chinese_traditional"] += 1

            # Latin alphabet (Basic Latin 0041-005A, 0061-007A + Latin Extended)
            elif (
                0x0041 <= code <= 0x005A
                or 0x0061 <= code <= 0x007A
                or 0x00C0 <= code <= 0x00FF
                or 0x0100 <= code <= 0x017F
            ):
                char_counts["latin"] += 1

        # Determine the dominant script
        # Arabic
        if char_counts["arabic"] > 0:
            return Locale.arabic

        # Korean
        if char_counts["korean"] > 0:
            return Locale.korean

        # Thai
        if char_counts["thai"] > 0:
            return Locale.thai

        # Japanese (if hiragana or katakana present, it's Japanese)
        if char_counts["japanese_hiragana"] > 0 or char_counts["japanese_katakana"] > 0:
            return Locale.japanese

        # Chinese (if CJK ideographs but no kana)
        # Default to simplified Chinese as it's more common
        # Traditional Chinese detection would require checking specific character variants
        if char_counts["chinese_simplified"] > 0:
            # Try to detect traditional vs simplified by checking for specific characters
            # This is a simplified heuristic
            traditional_indicators = sum(
                1
                for c in text
                if ord(c)
                in {
                    0x7E41,
                    0x9AD4,
                    0x5B57,  # 繁體字 (traditional characters)
                }
            )
            if traditional_indicators > 0:
                return Locale.taiwan_chinese
            return Locale.chinese

        # Cyrillic (Russian or other Cyrillic-based languages)
        if char_counts["cyrillic"] > 0:
            return Locale.russian

        # Latin alphabet (English and other Latin-based languages)
        if char_counts["latin"] > 0 and return_english_for_latin:
            return Locale.american_english

        # No specific script detected
        return None

    def _get_write_font(
        self,
        text: str,
        size: int,
        style: FontStyle,
        *,
        locale: Locale | None,
        sans: bool,
        gothic: bool,
    ) -> ImageFont.FreeTypeFont:
        font = self.get_font(size, style, locale=locale, sans=sans, gothic=gothic)
        codepoints = _font_codepoints(font.path)

        if any(ord(char) not in codepoints for char in text):
            font = self.get_font(size, style, locale=locale)
            codepoints = _font_codepoints(font.path)

        missing = {c for c in text if c.isprintable() and ord(c) not in codepoints}
        if not missing:
            return font

        # CJK fonts cover symbols like ★ that the Latin, Thai and Arabic fonts lack
        fallback = self.get_font(size, style, locale=Locale.japanese, sans=sans, gothic=gothic)
        fallback_codepoints = _font_codepoints(fallback.path)
        fallback_chars = frozenset(c for c in missing if ord(c) in fallback_codepoints)
        if not fallback_chars:
            return font
        return FallbackFont(font, fallback, fallback_chars)

    def write(
        self,
        text: LocaleStr | str,
        *,
        size: int,
        position: tuple[float, float],
        color: tuple[int, int, int] | None = None,
        style: FontStyle = "regular",
        emphasis: Literal["high", "medium", "low"] = "high",
        anchor: str | None = None,
        max_width: int | None = None,
        max_lines: int = 1,
        locale: Locale | None = None,
        no_write: bool = False,
        title_case: bool = False,
        upper: bool = False,
        sans: bool = False,
        gothic: bool = False,
        stroke_width: int = 0,
        stroke_color: tuple[int, int, int] | None = None,
        align_center: bool = False,
        textbox_size: tuple[int, int] = (0, 0),
        dynamic_fontsize: bool = False,
        auto_detect_font: bool = True,
    ) -> TextBBox:
        """Returns (left, top, right, bottom) of the text bounding box."""
        if not text:
            return TextBBox(0, 0, 0, 0)

        if isinstance(text, str):
            translated_text = text
        else:
            translated_text = translator.translate(
                text, locale or self.locale, title_case=title_case
            )

        if upper:
            translated_text = translated_text.upper()

        # Auto-detect font based on text content if requested
        target_locale = locale
        if auto_detect_font:
            detected_locale = self.detect_locale_from_text(translated_text)
            if detected_locale is not None:
                target_locale = detected_locale

        if dynamic_fontsize:
            if max_width is None:
                msg = "max_width must be provided when dynamic_fontsize is True"
                raise ValueError(msg)

            size = self.calc_dynamic_fontsize(
                translated_text,
                max_width=max_width,
                max_size=size,
                font=self._get_write_font(
                    translated_text, size, style, locale=target_locale, sans=sans, gothic=gothic
                ),
            )

        font = self._get_write_font(
            translated_text, size, style, locale=target_locale, sans=sans, gothic=gothic
        )

        if max_width is not None and not dynamic_fontsize:
            translated_text = self.wrap_text(
                translated_text,
                max_width=max_width,
                max_lines=max_lines,
                font=font,
                locale=target_locale or self.locale,
            )

        if align_center:
            y_text = position[1]
            lines = translated_text.split("\n")

            for line in lines:
                line_textbbox = self.draw.textbbox(
                    (0, 0), line, font=font, anchor="lt", font_size=size
                )
                line_width, line_height = (
                    line_textbbox[2] - line_textbbox[0],
                    line_textbbox[3] - line_textbbox[1],
                )
                self.draw.text(
                    (position[0] + (textbox_size[0] - line_width) / 2, y_text),
                    line,
                    font=font,
                    fill=self._get_text_color(color, emphasis),
                )
                y_text += line_height + 10
        elif not no_write:
            self.draw.text(
                position,
                translated_text,
                font=font,
                fill=self._get_text_color(color, emphasis),
                anchor=anchor,
                stroke_width=stroke_width,
                stroke_fill=stroke_color,
            )

        textbbox = self.draw.textbbox(
            position, translated_text, font=font, anchor=anchor, font_size=size
        )
        return TextBBox(*(int(i) for i in textbbox))

    @classmethod
    def open_static(
        cls,
        url: str,
        *,
        size: tuple[int, int] | None = None,
        mask_color: tuple[int, int, int] | None = None,
        opacity: float = 1.0,
    ) -> Image.Image:
        try:
            image_path = get_static_img_path(url)
        except ValueError:
            return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        else:
            return cls.open_image(image_path, size, mask_color=mask_color, opacity=opacity)

    def open_asset(
        self,
        filename: str,
        *,
        folder: str | None = None,
        size: tuple[int, int] | None = None,
        mask_color: tuple[int, int, int] | None = None,
        opacity: float = 1.0,
    ) -> Image.Image:
        folder = folder or self.folder
        path = pathlib.Path(f"hoyo-buddy-assets/assets/{folder}/{filename}")
        return self.open_image(path, size, mask_color=mask_color, opacity=opacity)

    @classmethod
    def circular_crop(cls, image: Image.Image) -> Image.Image:
        """Crop an image into a circle."""
        path = pathlib.Path("hoyo-buddy-assets/assets/circular_mask.png")
        mask = cls.open_image(path, image.size)
        return cls.mask_image_with_image(image, mask)

    def modify_image_for_build_card(
        self,
        image: Image.Image,
        *,
        target_width: int,
        target_height: int,
        mask: Image.Image,
        background_color: tuple[int, int, int] | None = None,
        zoom: float = 1.0,
        top_crop: bool = False,
    ) -> Image.Image:
        if top_crop:
            image = self.ratio_resize(image, width=target_width)
            image = self.top_crop(image, target_height)
        else:
            image = self.resize_crop(image, (target_width, target_height), zoom=zoom)

        if self.dark_mode:
            overlay = Image.new("RGBA", image.size, self.apply_color_opacity((0, 0, 0), 0.1))
            image = Image.alpha_composite(image, overlay)

        if background_color is not None:
            new_im = Image.new("RGBA", (target_width, target_height), background_color)
            new_im.alpha_composite(image)
            return self.mask_image_with_image(new_im, mask)

        return self.mask_image_with_image(image, mask)

    @staticmethod
    def mask_image_with_image(image: Image.Image, mask: Image.Image) -> Image.Image:
        overlay = Image.new("RGBA", mask.size)
        return Image.composite(image, overlay, mask)

    @staticmethod
    def draw_roll_track(
        im: Image.Image,
        pos: tuple[int, int],
        size: tuple[int, int],
        *,
        rolls: int,
        max_rolls: int,
        color: tuple[int, int, int],
        empty_color: tuple[int, int, int],
        gap: int,
    ) -> None:
        """Draw a sub stat's rolls as a track of max_rolls slots, one filled slot per roll."""
        scale = 4  # Supersample for anti-aliased slot ends
        width, height = size
        layer = Image.new("RGBA", (width * scale, height * scale))
        draw = ImageDraw.Draw(layer)
        slot_width = (width - gap * (max_rolls - 1)) / max_rolls

        for i in range(max_rolls):
            x = i * (slot_width + gap)
            draw.rounded_rectangle(
                (x * scale, 0, (x + slot_width) * scale - 1, height * scale - 1),
                radius=height * scale / 2,
                fill=(*color, 255) if i < rolls else (*empty_color, 60),
            )

        im.alpha_composite(layer.resize(size, Image.Resampling.LANCZOS), pos)

    @classmethod
    def create_pattern_blob(
        cls,
        *,
        color: tuple[int, int, int],
        rotation: float,
        pattern: Image.Image,
        blob: Image.Image,
        pattern_opacity: float = 0.97,
    ) -> Image.Image:
        pattern_color = cls.blend_color(color, (0, 0, 0), pattern_opacity)

        # Mask pattern and blob with colors
        colored_pattern = cls.mask_image_with_color(pattern, pattern_color)
        colored_blob = cls.mask_image_with_color(blob, color)

        # Crop pattern to blob size and mask it with blob shape
        colored_pattern = cls.resize_crop(colored_pattern, blob.size)
        colored_pattern = cls.mask_image_with_image(colored_pattern, blob)

        # Paste blob, then pattern
        result = Image.new("RGBA", blob.size)
        result.alpha_composite(colored_blob)
        result.alpha_composite(colored_pattern)
        return result.rotate(rotation, resample=Image.Resampling.BICUBIC, expand=True)

    @staticmethod
    def hex_to_hsl(hex_color: str) -> tuple[int, int, int]:
        # Remove '#' if present
        hex_color = hex_color.lstrip("#")

        # Convert hex to RGB
        r = int(hex_color[0:2], 16) / 255.0
        g = int(hex_color[2:4], 16) / 255.0
        b = int(hex_color[4:6], 16) / 255.0

        # Find min and max values
        cmin = min(r, g, b)
        cmax = max(r, g, b)
        delta = cmax - cmin

        # Calculate hue
        if delta == 0:
            h = 0
        elif cmax == r:
            h = ((g - b) / delta) % 6
        elif cmax == g:
            h = (b - r) / delta + 2
        else:
            h = (r - g) / delta + 4

        h = round(h * 60)
        if h < 0:
            h += 360

        # Calculate lightness
        l = (cmax + cmin) / 2

        # Calculate saturation
        s = 0 if delta == 0 else delta / (1 - abs(2 * l - 1))

        # Convert to percentages
        s = round(s * 100)
        l = round(l * 100)

        return (h, s, l)

    @staticmethod
    def hsl_to_hex(hsl_color: tuple[int, int, int]) -> str:
        h, s, l = hsl_color
        h /= 360
        s /= 100
        l /= 100

        if s == 0:
            r = g = b = l
        else:

            def hue_to_rgb(p: float, q: float, t: float) -> float:
                if t < 0:
                    t += 1
                if t > 1:
                    t -= 1
                if t < 1 / 6:
                    return p + (q - p) * 6 * t
                if t < 1 / 2:
                    return q
                if t < 2 / 3:
                    return p + (q - p) * (2 / 3 - t) * 6
                return p

            q = l * (1 + s) if l < 0.5 else l + s - l * s
            p = 2 * l - q
            r = hue_to_rgb(p, q, h + 1 / 3)
            g = hue_to_rgb(p, q, h)
            b = hue_to_rgb(p, q, h - 1 / 3)

        r = round(r * 255)
        g = round(g * 255)
        b = round(b * 255)

        return f"#{r:02x}{g:02x}{b:02x}"

    def get_agent_special_stat_color(self, agent_color: str) -> tuple[int, int, int]:
        agent_color_hsl = self.hex_to_hsl(agent_color)
        agent_special_color_hsl = (agent_color_hsl[0], 40, 50)
        agent_special_color = self.hex_to_rgb(self.hsl_to_hex(agent_special_color_hsl))
        return self.blend_color(agent_special_color, (20, 20, 20), 0.6)

    @staticmethod
    def save_image(img: Image.Image, *, step: float = 0.95) -> io.BytesIO:
        """Save an image to a BytesIO object, resizing it if it exceeds the Discord file size limit."""
        while True:
            bytes_obj = io.BytesIO()
            # The lowest lossless effort is still pixel-identical, and encodes build cards
            # ~10x faster than the default for ~25% bigger files
            img.save(bytes_obj, format="WEBP", lossless=True, quality=0, method=0)
            size_in_bytes = bytes_obj.tell()

            if size_in_bytes < DC_MAX_FILESIZE:
                break

            width, height = img.size
            img = img.resize((int(width * step), int(height * step)), Image.Resampling.LANCZOS)

        return bytes_obj

    @staticmethod
    def save_animated(
        frames: Iterable[tuple[Image.Image, int]],
        size: tuple[int, int],
        *,
        quality: int = ANIMATED_CARD_QUALITY,
        method: int = ANIMATED_CARD_METHOD,
    ) -> io.BytesIO:
        """Encode RGBA frames and their durations in ms into a looping animated WEBP, one at a time.

        Uses Pillow's internal WebP animation encoder (what Image.save(save_all=True) uses), since
        save_all needs every frame in memory up front.
        """
        # A high max keyframe distance since most of the card is static between frames
        encoder = _webp.WebPAnimEncoder(size, 0, 0, False, 0, 300, False, False)
        timestamp = 0
        for frame, duration in frames:
            encoder.add(frame.getim(), timestamp, False, quality, 100, method)
            timestamp += duration
        encoder.add(None, timestamp, False, quality, 100, method)
        return io.BytesIO(encoder.assemble("", "", ""))

    @staticmethod
    def extract_layer(on_black: Image.Image, on_white: Image.Image) -> Image.Image:
        """Recover a layer's colors and alpha from the layer drawn on opaque black and white.

        A layer with color c and alpha a drawn over an opaque color b gives c * a + b * (1 - a), so
        drawing it over black gives c * a and the difference from white is 255 * (1 - a).
        """
        black = np.asarray(on_black.convert("RGB"), dtype=np.float32)
        white = np.asarray(on_white.convert("RGB"), dtype=np.float32)
        alpha = (255 - (white - black).mean(axis=2))[..., None]
        color = np.divide(black * 255, alpha, out=np.zeros_like(black), where=alpha > 0)
        rgba = np.concatenate((color, alpha), axis=2).clip(0, 255).round().astype(np.uint8)
        return Image.fromarray(rgba, "RGBA")

    @classmethod
    def draw_animated_card(
        cls,
        background: Image.Image,
        draw_foreground: Callable[[Image.Image], None],
        *,
        animation_path: pathlib.Path,
        offset: tuple[int, int],
        fallback: Callable[[], io.BytesIO],
        area_pos: tuple[int, int] = (0, 0),
        mask: Image.Image | None = None,
        quality: int = ANIMATED_CARD_QUALITY,
        method: int = ANIMATED_CARD_METHOD,
    ) -> io.BytesIO:
        """Draw a card with an animated image between its background and foreground, at
        ANIMATED_CARD_SCALE.

        Args:
            background: The card's background.
            draw_foreground: Draws the card's foreground onto an opaque image the background's size.
            animation_path: Path of the pre-rendered animated WEBP, already scaled and cropped to the
                art area, see scripts/spine_common.py.
            offset: The animation's uncropped top-left in the art area.
            fallback: Draws the static card, for when the animated one is too big for Discord.
            area_pos: The art area's top-left on the card.
            mask: The art area's mask, its alpha is applied to every frame.
            quality: WEBP quality.
            method: WEBP method.
        """
        return cls.draw_animated_areas(
            background,
            draw_foreground,
            [AnimatedArea(animation_path, offset, area_pos, mask)],
            fallback=fallback,
            quality=quality,
            method=method,
        )

    @classmethod
    def draw_animated_areas(
        cls,
        background: Image.Image,
        draw_foreground: Callable[[Image.Image], None],
        areas: Sequence[AnimatedArea],
        *,
        fallback: Callable[[], io.BytesIO],
        scale: float = ANIMATED_CARD_SCALE,
        quality: int = ANIMATED_CARD_QUALITY,
        method: int = ANIMATED_CARD_METHOD,
    ) -> io.BytesIO:
        """Draw a card with animated images between its background and foreground. A single
        animation keeps its own frames, several are resampled to play together, see
        _resample_frames.

        Args:
            background: The card's background.
            draw_foreground: Draws the card's foreground onto an opaque image the background's size.
            areas: The animations and their art areas, which mustn't overlap.
            fallback: Draws the static card, for when the animated one is too big for Discord.
            scale: Scale of the animated card relative to the static card, which the animations
                are already at.
            quality: WEBP quality.
            method: WEBP method.
        """
        full_size = background.size
        size = (round(full_size[0] * scale), round(full_size[1] * scale))

        # The art areas' edges can fall between pixels at this scale, where the frames leave part
        # of a pixel to the background, so the first frames are drawn into a band along them like
        # static images. Only the band, since the rest would show through where the frames move.
        art = Image.new("RGBA", full_size)
        area_mask = Image.new("L", full_size)
        for area in areas:
            with Image.open(area.path) as animation:
                first = animation.convert("RGBA")
            first = first.resize(
                (round(first.width / scale), round(first.height / scale)), Image.Resampling.LANCZOS
            )
            local_pos = (max(area.offset[0], 0), max(area.offset[1], 0))
            first_pos = (area.pos[0] + local_pos[0], area.pos[1] + local_pos[1])
            art.alpha_composite(first, first_pos)
            first_box = (*local_pos, local_pos[0] + first.width, local_pos[1] + first.height)
            if area.mask is None:
                area_mask.paste(
                    255, (*first_pos, first_pos[0] + first.width, first_pos[1] + first.height)
                )
            else:
                # Cropping past the mask's edges pads it with transparency
                area_mask.paste(area.mask.getchannel("A").crop(first_box), first_pos)
        # A band one scaled pixel wide
        inner = area_mask.filter(ImageFilter.MinFilter(2 * math.ceil(1 / scale) + 1))
        band = ImageChops.subtract(area_mask, inner)
        art.putalpha(ImageChops.multiply(art.getchannel("A"), band))
        background = Image.alpha_composite(background, art).resize(size, Image.Resampling.LANCZOS)

        # Drawn on black and white to recover the foreground's true colors and alpha, resizing is
        # linear so it can happen before the recovery
        layers: list[Image.Image] = []
        for color in (BLACK, WHITE):
            layer = Image.new("RGBA", full_size, color)
            draw_foreground(layer)
            layers.append(layer.convert("RGB").resize(size, Image.Resampling.LANCZOS))
        foreground = cls.extract_layer(*layers)

        # The animations are cropped to the art areas, so their cropped top-lefts are clamped to them
        positions = [
            (
                round(area.pos[0] * scale) + max(round(area.offset[0] * scale), 0),
                round(area.pos[1] * scale) + max(round(area.offset[1] * scale), 0),
            )
            for area in areas
        ]

        def frames() -> Iterator[tuple[Image.Image, int]]:
            if len(areas) == 1:
                area_frames = (
                    ([im], duration) for im, duration in cls._masked_frames(areas[0], scale)
                )
            else:
                area_frames = cls._resample_frames(areas, scale)
            for ims, duration in area_frames:
                card = background.copy()
                for im, pos in zip(ims, positions, strict=True):
                    card.alpha_composite(im, pos)
                card.alpha_composite(foreground)
                yield card, duration

        result = cls.save_animated(frames(), size, quality=quality, method=method)
        if result.getbuffer().nbytes > DC_MAX_FILESIZE:
            return fallback()
        return result

    @staticmethod
    def _masked_frames(area: AnimatedArea, scale: float) -> Iterator[tuple[Image.Image, int]]:
        """Decode an animation's frames with its art area's mask applied, and their durations in
        ms.
        """
        x, y = (max(round(p * scale), 0) for p in area.offset)
        with Image.open(area.path) as animation:
            frame_mask = None
            if area.mask is not None:
                mask_size = (round(area.mask.width * scale), round(area.mask.height * scale))
                frame_mask = (
                    area.mask.getchannel("A")
                    .resize(mask_size, Image.Resampling.LANCZOS)
                    .crop((x, y, x + animation.width, y + animation.height))
                )
            for frame in ImageSequence.Iterator(animation):
                im = frame.convert("RGBA")
                if frame_mask is not None:
                    im.putalpha(ImageChops.multiply(im.getchannel("A"), frame_mask))
                yield im, frame.info["duration"]

    @classmethod
    def _looped_frames(cls, area: AnimatedArea, scale: float) -> Iterator[tuple[Image.Image, int]]:
        """Decode an animation's masked frames forever, with the times they end at in ms."""
        end = 0
        while True:
            for im, duration in cls._masked_frames(area, scale):
                end += max(duration, 1)
                yield im, end

    @classmethod
    def _resample_frames(
        cls, areas: Sequence[AnimatedArea], scale: float
    ) -> Iterator[tuple[list[Image.Image], int]]:
        """Resample animations to ANIMATED_TEAM_CARD_FPS over the longest one's loop, up to
        ANIMATED_TEAM_CARD_MAX_DURATION, with shorter ones repeating within it. Decodes one frame
        of each animation at a time.

        Yields:
            Each animation's frame at the same time, and the frames' duration in ms.
        """
        loop = min(
            max(_webp_duration(area.path) for area in areas), ANIMATED_TEAM_CARD_MAX_DURATION * 1000
        )
        interval = 1000 / ANIMATED_TEAM_CARD_FPS
        streams = [cls._looped_frames(area, scale) for area in areas]
        current = [next(stream) for stream in streams]

        for i in range(max(round(loop / interval), 1)):
            start = round(i * interval)
            for j, stream in enumerate(streams):
                while start >= current[j][1]:
                    current[j] = next(stream)
            yield [im for im, _ in current], round((i + 1) * interval) - start

    @staticmethod
    def draw_gradient_background(
        width: int,
        height: int,
        color1: tuple[int, int, int],
        color2: tuple[int, int, int],
        pos1: tuple[float, float],
        pos2: tuple[float, float],
    ) -> Image.Image:
        x1, y1 = pos1[0] * (width - 1), pos1[1] * (height - 1)
        x2, y2 = pos2[0] * (width - 1), pos2[1] * (height - 1)

        dx, dy = x2 - x1, y2 - y1
        gradient_len_sq = dx**2 + dy**2

        if gradient_len_sq == 0:
            return Image.new("RGB", (width, height), color1)

        y_coords, x_coords = np.mgrid[0:height, 0:width]
        dot_product = (x_coords - x1) * dx + (y_coords - y1) * dy
        factor = np.clip(dot_product / gradient_len_sq, 0, 1)
        factor = factor[..., np.newaxis]

        c1 = np.array(color1)
        c2 = np.array(color2)

        image_array = c1 * (1 - factor) + c2 * factor
        image_array = image_array.astype(np.uint8)

        return Image.fromarray(image_array, "RGB")

    @staticmethod
    def extract_main_colors(
        image: Image.Image, n_colors: int = 2, center_crop: float = 0.6
    ) -> list[tuple[int, int, int]]:
        w, h = image.size
        crop_w, crop_h = int(w * center_crop), int(h * center_crop)
        left, top = (w - crop_w) // 2, (h - crop_h) // 2
        image = image.crop((left, top, left + crop_w, top + crop_h))
        image.thumbnail((100, 100), Image.Resampling.LANCZOS)
        image = image.convert("RGB")

        quantized_image = image.quantize(colors=n_colors, method=Image.Quantize.MEDIANCUT)

        palette = quantized_image.getpalette()
        if palette is None:
            logger.warning("Palette is None, returning default colors.")
            return [(0, 0, 0), (255, 255, 255)]

        return [tuple(palette[i : i + 3]) for i in range(0, n_colors * 3, 3)]  # pyright: ignore[reportReturnType]
