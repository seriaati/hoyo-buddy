from __future__ import annotations

from typing import TYPE_CHECKING

from discord import ButtonStyle

from hoyo_buddy.constants import EQUIP_ID_TO_ARTIFACT_POS
from hoyo_buddy.db import get_locale
from hoyo_buddy.emojis import get_artifact_pos_emoji
from hoyo_buddy.exceptions import InvalidQueryError
from hoyo_buddy.hoyo.clients.ambr import AmbrAPIClient
from hoyo_buddy.ui import Button, ClassicSessionView, SessionState
from hoyo_buddy.utils import ephemeral

if TYPE_CHECKING:
    from discord import Member, User

    from hoyo_buddy.embeds import DefaultEmbed
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction


class ArtifactSetState(SessionState):
    artifact_set_id: str


class ArtifactSetUI(ClassicSessionView[ArtifactSetState]):
    kind = "gi_search_artifact_set"
    state_model = ArtifactSetState

    def __init__(
        self,
        artifact_set_id: str,
        *,
        author: User | Member,
        locale: Locale,
        state: ArtifactSetState | None = None,
        sid: str | None = None,
    ) -> None:
        state = state or ArtifactSetState(author_id=author.id, artifact_set_id=artifact_set_id)
        super().__init__(state, sid=sid, author=author, locale=locale)
        self._artifact_embeds: dict[str, DefaultEmbed] = {}

    @classmethod
    async def restore(cls, sid: str, state: ArtifactSetState, i: Interaction) -> ArtifactSetUI:
        view = cls(
            state.artifact_set_id, author=i.user, locale=await get_locale(i), state=state, sid=sid
        )
        await view._load()
        return view

    async def _load(self) -> None:
        try:
            artifact_id = int(self.state.artifact_set_id)
        except ValueError as e:
            raise InvalidQueryError from e

        async with AmbrAPIClient(self.locale) as api:
            artifact_set_detail = await api.fetch_artifact_set_detail(artifact_id)

            self._artifact_embeds = {
                artifact.pos: api.get_artifact_embed(artifact_set_detail, artifact)
                for artifact in artifact_set_detail.artifacts
            }

        for pos in self._artifact_embeds:
            self.add_item(ArtifactPosButton(pos))

    async def start(self, i: Interaction) -> None:
        await i.response.defer(ephemeral=ephemeral(i))
        await self._load()

        embed = next(iter(self._artifact_embeds.values()), None)
        await self.save(i)
        self.message = await i.edit_original_response(embed=embed, view=self)


class ArtifactPosButton(Button["ArtifactSetUI"]):
    def __init__(self, pos: str) -> None:
        super().__init__(
            style=ButtonStyle.blurple,
            emoji=get_artifact_pos_emoji(EQUIP_ID_TO_ARTIFACT_POS[pos]),
            custom_id=f"artifact_set_pos_{pos}",
        )
        self.pos = pos

    async def callback(self, i: Interaction) -> None:
        await i.response.edit_message(embed=self.view._artifact_embeds[self.pos])
