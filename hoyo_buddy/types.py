import asyncio
from collections import defaultdict
from collections.abc import Mapping
from typing import Any, Literal, TypeAlias

import discord
import enka
import genshin

from . import models
from .bot import HoyoBuddy
from .enums import Game, Locale
from .hoyo.clients import ambr, yatta

Challenge: TypeAlias = (
    genshin.models.StarRailChallenge
    | genshin.models.SpiralAbyss
    | genshin.models.StarRailPureFiction
    | genshin.models.StarRailAPCShadow
    | genshin.models.ImgTheaterData
    | genshin.models.ShiyuDefense
    | genshin.models.DeadlyAssault
    | genshin.models.AnnihilationSimulacrum
    | genshin.models.LabyrinthSummary
    | genshin.models.HardChallenge
    | genshin.models.AnomalyRecord
    | genshin.models.ShiyuDefenseV2
)
ChallengeWithLang: TypeAlias = (
    models.StarRailChallenge
    | models.SpiralAbyss
    | models.StarRailPureFiction
    | models.StarRailAPCShadow
    | models.ImgTheaterData
    | models.ShiyuDefense
    | models.DeadlyAssault
    | models.AnnihilationSimulacrum
    | models.LabyrinthSummary
    | models.HardChallenge
    | models.AnomalyRecord
    | models.ShiyuDefenseV2
)
ChallengeWithBuff: TypeAlias = (
    genshin.models.StarRailAPCShadow
    | genshin.models.ImgTheaterData
    | genshin.models.StarRailPureFiction
    | genshin.models.ShiyuDefense
    | genshin.models.DeadlyAssault
    | genshin.models.AnomalyRecord
)
Buff: TypeAlias = (
    genshin.models.TheaterBuff
    | genshin.models.ChallengeBuff
    | genshin.models.ShiyuDefenseBuff
    | genshin.models.DeadlyAssaultBuff
)

Character: TypeAlias = (
    models.HoyolabHSRCharacter
    | enka.gi.Character
    | enka.hsr.Character
    | genshin.models.ZZZPartialAgent
    | models.HoyolabGICharacter
    | models.ZZZEnkaCharacter
)
HoyolabCharacter: TypeAlias = (
    models.HoyolabHSRCharacter | models.HoyolabGICharacter | genshin.models.ZZZPartialAgent
)

Interaction: TypeAlias = discord.Interaction[HoyoBuddy]
User: TypeAlias = discord.User | discord.Member | None
Builds: TypeAlias = (
    dict[str, list[enka.gi.Build]]
    | dict[str, list[enka.hsr.Build]]
    | dict[str, list[enka.zzz.Build]]
)

ItemCategory: TypeAlias = ambr.ItemCategory | yatta.ItemCategory
AutocompleteChoices: TypeAlias = Mapping[
    Game, Mapping[ItemCategory, Mapping[Locale, list[discord.app_commands.Choice[str]]]]
]
Tasks: TypeAlias = defaultdict[
    Game, defaultdict[ItemCategory, dict[Locale, asyncio.Task[list[Any]]]]
]

type OpenGameRegion = Literal["global", "cn", "vn", "sea", "america", "asia", "jp", "kr"]
type OpenGameGame = Literal["ys", "cg_ys", "sr", "cg_sr", "zzz", "cg_nap", "bh3"]
type AutoTaskType = Literal[
    "mimo_task", "mimo_buy", "mimo_draw", "redeem", "checkin", "accompany", "gacha_import"
]
type SleepTime = Literal[
    "planet_market",
    "checkin",
    "accompany",
    "accompany_read",
    "accompany_read_sync",
    "dm",
    "redeem",
    "mimo_task",
    "mimo_comment",
    "mimo_lottery",
    "mimo_shop",
    "mimo_snipe",
    "search_autofill",
    "notes_check",
    "gacha_import",
]

type FontStyle = Literal[
    "light",
    "regular",
    "medium",
    "bold",
    "black",
    "light_italic",
    "regular_italic",
    "medium_italic",
    "bold_italic",
    "black_italic",
]
type HardChallengeMode = Literal["single", "multi"]

type CardData = (
    models.GICardData | models.HSRCardData | models.ZZZTemp1CardData | models.ZZZTemp2CardData
)

type CardImageType = Literal["single", "team"]
