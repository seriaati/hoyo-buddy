# pyright: reportAssignmentType=false
from __future__ import annotations

import copy
import datetime
import pickle
from typing import TYPE_CHECKING, Any, cast

import genshin
import pydantic
from loguru import logger
from tortoise import fields
from tortoise.exceptions import IntegrityError

from hoyo_buddy.constants import UTC_8
from hoyo_buddy.enums import ChallengeType

from .base import BaseModel

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hoyo_buddy.types import Challenge, ChallengeWithLang


CHALLENGE_MODELS: dict[ChallengeType, type[Challenge]] = {
    ChallengeType.SPIRAL_ABYSS: genshin.models.SpiralAbyss,
    ChallengeType.IMG_THEATER: genshin.models.ImgTheaterData,
    ChallengeType.SHIYU_DEFENSE: genshin.models.ShiyuDefense,
    ChallengeType.ASSAULT: genshin.models.DeadlyAssault,
    ChallengeType.ANNIHILATION: genshin.models.AnnihilationSimulacrum,
    ChallengeType.LABYRINTH: genshin.models.LabyrinthSummary,
    ChallengeType.APC_SHADOW: genshin.models.StarRailAPCShadow,
    ChallengeType.MOC: genshin.models.StarRailChallenge,
    ChallengeType.PURE_FICTION: genshin.models.StarRailPureFiction,
    ChallengeType.HARD_CHALLENGE: genshin.models.HardChallenge,
    ChallengeType.ANOMALY: genshin.models.AnomalyRecord,
}


def _fill_missing_defaults(obj: object) -> None:
    """Set defaults for fields added to the models after the data was pickled."""
    if isinstance(obj, pydantic.BaseModel):
        values = vars(obj)
        for name, field in type(obj).model_fields.items():
            if name not in values and not field.is_required():
                values[name] = field.get_default(call_default_factory=True)
        children = list(values.values())
    elif isinstance(obj, list | tuple | set | frozenset):
        children = list(obj)
    elif isinstance(obj, dict):
        children = list(obj.values())
    else:
        return

    for child in children:
        _fill_missing_defaults(child)


class ChallengeHistory(BaseModel):
    uid = fields.BigIntField(index=True)
    season_id = fields.IntField()
    name: fields.Field[str | None] = fields.CharField(max_length=64, null=True)
    challenge_type = fields.CharEnumField(ChallengeType, max_length=32)
    data: fields.Field[bytes | None] = fields.BinaryField(null=True)
    start_time = fields.DatetimeField()
    end_time = fields.DatetimeField()
    lang: fields.Field[str | None] = fields.CharField(max_length=5, null=True)
    json_data: fields.Field[dict[str, Any] | None] = fields.JSONField(null=True)

    class Meta:
        unique_together = ("uid", "season_id", "challenge_type")
        ordering = ("-end_time",)

    @property
    def duration_str(self) -> str:
        start_time = self.start_time.astimezone(UTC_8)
        end_time = self.end_time.astimezone(UTC_8)
        return f"{start_time:%Y-%m-%d} ~ {end_time:%Y-%m-%d}"

    @property
    def parsed_data(self) -> ChallengeWithLang:
        """Parsed challenge data from binary pickled data."""
        if self.json_data is None:
            if self.data is None:
                # This shouldn't happen, data could be None because of migration to use json_data
                msg = "Both json_data and data are None in ChallengeHistory"
                raise ValueError(msg)
            challenge = pickle.loads(self.data)
            _fill_missing_defaults(challenge)
        else:
            challenge = self.load_data(self.json_data, challenge_type=self.challenge_type)

        lang = getattr(challenge, "lang", None)
        if lang is None:
            # NOTE: Backward compatibility, old data has lang attr, new data doesn't
            challenge.__dict__["lang"] = self.lang  # pyright: ignore[reportIndexIssue]
        return cast("ChallengeWithLang", challenge)

    @classmethod
    def load_data(cls, raw: Mapping[str, Any], *, challenge_type: ChallengeType) -> Challenge:
        # Create a deep copy to prevent Pydantic field validators from modifying the original data
        raw_copy = copy.deepcopy(raw)

        model = CHALLENGE_MODELS.get(challenge_type)
        if model is None:
            msg = f"Loading data for {challenge_type} is not implemented."
            raise NotImplementedError(msg)

        if challenge_type is ChallengeType.SHIYU_DEFENSE and "pass_fifth_floor" in raw_copy:
            model = genshin.models.ShiyuDefenseV2

        return model.model_validate(raw_copy)

    @classmethod
    async def add_data(
        cls,
        *,
        uid: int,
        challenge_type: ChallengeType,
        season_id: int,
        raw: Mapping[str, Any],
        lang: str,
    ) -> None:
        data = cls.load_data(raw, challenge_type=challenge_type)

        if isinstance(
            data,
            genshin.models.SpiralAbyss
            | genshin.models.DeadlyAssault
            | genshin.models.AnnihilationSimulacrum,
        ):
            start_time = data.start_time
            end_time = data.end_time
            name = None
        elif isinstance(data, genshin.models.ImgTheaterData):
            start_time = data.schedule.start_datetime
            end_time = data.schedule.end_datetime
            name = None
        elif isinstance(data, (genshin.models.ShiyuDefense, genshin.models.ShiyuDefenseV2)):
            start_time = data.begin_time
            end_time = data.end_time
            name = None
        elif isinstance(data, genshin.models.HardChallenge):
            season = data.season
            start_time = season.start_at
            end_time = season.end_at
            name = season.name
        elif isinstance(data, genshin.models.AnomalyRecord):
            season = data.season
            start_time = season.begin_time.datetime
            end_time = season.end_time.datetime
            name = season.name
        elif isinstance(data, genshin.models.LabyrinthSummary):
            # The API only gives the time left in the season, so the season starts when it
            # was first fetched; later updates keep that start time
            start_time = datetime.datetime.now(datetime.UTC)
            end_time = start_time + data.season.time_remaining
            name = None
        else:
            season = next((season for season in data.seasons if season.id == season_id), None)
            if season is None:
                logger.error(f"Cannot find season with id {season_id} in add_data")
                return
            start_time = season.begin_time.datetime
            end_time = season.end_time.datetime
            name = season.name

        try:
            await cls.create(
                uid=uid,
                season_id=season_id,
                challenge_type=challenge_type,
                start_time=start_time,
                end_time=end_time,
                name=name,
                lang=lang,
                json_data=raw,
            )
        except IntegrityError:
            values: dict[str, Any] = {
                "name": name,
                "lang": lang,
                "json_data": raw,
                "end_time": end_time,
            }
            if challenge_type is not ChallengeType.LABYRINTH:
                values["start_time"] = start_time
            await cls.filter(uid=uid, season_id=season_id, challenge_type=challenge_type).update(
                **values
            )
