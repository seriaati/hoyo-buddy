import genshin.models

__all__ = (
    "AnnihilationSimulacrum",
    "AnomalyRecord",
    "DeadlyAssault",
    "HardChallenge",
    "ImgTheaterData",
    "LabyrinthSummary",
    "ShiyuDefense",
    "ShiyuDefenseV2",
    "SpiralAbyss",
    "StarRailAPCShadow",
    "StarRailChallenge",
    "StarRailPureFiction",
)


class ImgTheaterData(genshin.models.ImgTheaterData):
    lang: str


class StarRailChallenge(genshin.models.StarRailChallenge):
    lang: str


class SpiralAbyss(genshin.models.SpiralAbyss):
    lang: str


class StarRailPureFiction(genshin.models.StarRailPureFiction):
    lang: str


class StarRailAPCShadow(genshin.models.StarRailAPCShadow):
    lang: str


class ShiyuDefense(genshin.models.ShiyuDefense):
    lang: str


class DeadlyAssault(genshin.models.DeadlyAssault):
    lang: str


class AnnihilationSimulacrum(genshin.models.AnnihilationSimulacrum):
    lang: str


class HardChallenge(genshin.models.HardChallenge):
    lang: str


class LabyrinthSummary(genshin.models.LabyrinthSummary):
    lang: str


class AnomalyRecord(genshin.models.AnomalyRecord):
    lang: str


class ShiyuDefenseV2(genshin.models.ShiyuDefenseV2):
    lang: str
