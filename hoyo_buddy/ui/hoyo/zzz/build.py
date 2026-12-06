from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import discord
import szgf

from hoyo_buddy import emojis, ui
from hoyo_buddy.db.utils import get_locale
from hoyo_buddy.draw.card_data import CARD_DATA
from hoyo_buddy.utils.misc import create_bullet_list

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from hoyo_buddy.bot import HoyoBuddy
    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction, User


def replace_emojis(text: str) -> str:
    for name, emoji in emojis.ZZZ_STAT_EMOJIS.items():
        text = text.replace(f"<{name}>", emoji)
    for name, emoji in emojis.ZZZ_GUIDE_SKILL_TYPE_EMOJIS.items():
        text = text.replace(f"<{name}>", emoji)
    return text


def build_extra_sections(
    sections: list[szgf.Section],
) -> list[ui.TextDisplay | discord.ui.Separator]:
    if not sections:
        return []

    items = []
    items.append(discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large))
    for section in sections:
        text = ui.TextDisplay(
            f"## {replace_emojis(section.title)}\n{replace_emojis(section.description)}"
        )
        items.extend((text, discord.ui.Separator()))
    items.pop()  # Remove last separator
    return items


def set_guide_color(guide: szgf.ParsedGuide, container: ui.Container) -> None:
    card_data = CARD_DATA.zzz.get(str(guide.character.id))
    if card_data is not None:
        container.accent_color = int(card_data.color.lstrip("#"), 16)


def get_rarity_emoji(guide: szgf.ParsedGuide) -> str:
    rarity = guide.character.rarity
    if rarity == 5:
        return emojis.ZZZ_RANK_S
    return emojis.ZZZ_RANK_A


class ContainerButton(ui.Button["ZZZBuildView"]):
    def __init__(self, label: str, section: str) -> None:
        super().__init__(
            label=label, style=discord.ButtonStyle.primary, custom_id=f"zzz_build_{section}"
        )
        self.section = section

    async def callback(self, i: Interaction) -> None:
        # Rendering removes this item from the view, which unsets self.view
        view = self.view
        view.state.section = self.section
        view.render()
        await i.response.edit_message(view=view)


class ZZZBuildDiscContainer(ui.Container):
    def __init__(self, guide: szgf.ParsedGuide) -> None:
        discs = guide.discs
        if discs is None:
            discs = szgf.DiscSection(four_pieces=[], two_pieces=[], extra_sections=[])

        super().__init__(
            discord.ui.MediaGallery(discord.MediaGalleryItem(media=guide.character.banner or "")),
            ui.TextDisplay(
                f"# {get_rarity_emoji(guide)} {guide.character.name} | {emojis.ZZZ_DISC_ICON} Drive Disc Set(s)"
            ),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.large),
            ui.TextDisplay("## 4-Pc Drive Disc Sets"),
            *self.build_sets(discs.four_pieces),
            discord.ui.Separator(spacing=discord.SeparatorSpacing.large),
            ui.TextDisplay("## 2-Pc Drive Disc Sets"),
            *self.build_sets(discs.two_pieces),
            *build_extra_sections(discs.extra_sections),
        )

    def build_sets(
        self, pieces: list[szgf.DiscSetSection]
    ) -> list[ui.TextDisplay | discord.ui.Separator]:
        items = []
        if not pieces:
            return [ui.TextDisplay("No drive disc set information available.")]

        for disc_set in pieces:
            if disc_set.icon is None:
                item = ui.TextDisplay(
                    f"### {disc_set.name}\n{replace_emojis(disc_set.description)}"
                )
            else:
                item = ui.Section(
                    ui.TextDisplay(f"### {disc_set.name}\n{replace_emojis(disc_set.description)}"),
                    accessory=discord.ui.Thumbnail(media=disc_set.icon),
                )
            items.extend((item, discord.ui.Separator(spacing=discord.SeparatorSpacing.large)))
        items.pop()  # Remove last separator
        return items


class ZZZBuildWeaponContainer(ui.Container):
    def __init__(self, guide: szgf.ParsedGuide) -> None:
        weapons = guide.weapons
        super().__init__(
            discord.ui.MediaGallery(discord.MediaGalleryItem(media=guide.character.banner or "")),
            ui.TextDisplay(
                f"# {get_rarity_emoji(guide)} {guide.character.name} | {emojis.ZZZ_WENGINE_ICON} W-Engines"
            ),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.large),
            *self.build_weapons(weapons),
        )

    def build_weapons(
        self, sections: Sequence[szgf.ParsedWeaponSection | szgf.WeaponSection]
    ) -> list[ui.TextDisplay | discord.ui.Separator]:
        if not sections:
            return [ui.TextDisplay("No weapon information available.")]

        items = []
        for section in sections:
            if section.icon is not None:
                item = ui.Section(
                    ui.TextDisplay(f"## {section.name}\n{replace_emojis(section.description)}"),
                    accessory=discord.ui.Thumbnail(media=section.icon),
                )
            else:
                item = ui.TextDisplay(f"## {section.name}\n{replace_emojis(section.description)}")
            items.extend((item, discord.ui.Separator(spacing=discord.SeparatorSpacing.large)))
        items.pop()  # Remove last separator
        return items


class ZZZBuildSkillMindscapeContainer(ui.Container):
    def __init__(self, guide: szgf.ParsedGuide) -> None:
        skill_priority = guide.skill_priority
        mindscapes = guide.mindscapes

        super().__init__(
            discord.ui.MediaGallery(discord.MediaGalleryItem(media=guide.character.banner or "")),
            ui.TextDisplay(
                f"# {get_rarity_emoji(guide)} {guide.character.name} | {emojis.ZZZ_SKILL_TYPE_CORE} Ability & Mindscape Priority"
            ),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.large),
            ui.TextDisplay("## Ability Priority"),
            *self.build_skill_priority(skill_priority),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large),
            ui.TextDisplay("## Mindscapes"),
            *self.build_minscapes(mindscapes),
        )

    def build_skill_priority(
        self, skill_priority: szgf.SkillPrioritySection | None
    ) -> list[ui.TextDisplay]:
        if skill_priority is None:
            return [ui.TextDisplay("No skill priority information available.")]

        priority_strs = []
        for priority_group in skill_priority.priorities:
            priority_level_strs = []
            for skill_type in priority_group:
                emoji = emojis.ZZZ_GUIDE_SKILL_TYPE_EMOJIS.get(skill_type.value, "")
                priority_level_strs.append(f"{emoji} {skill_type.value.capitalize()}")
            priority_strs.append(" = ".join(priority_level_strs).strip())

        texts = [ui.TextDisplay(create_bullet_list(priority_strs, prefix="1. "))]
        if skill_priority.description:
            texts.append(ui.TextDisplay(replace_emojis(skill_priority.description)))
        return texts

    def build_minscapes(self, mindscapes: list[szgf.MindscapeSection]) -> list[ui.TextDisplay]:
        if not mindscapes:
            return [ui.TextDisplay("No mindscape information available.")]

        items = []
        for mindscape in mindscapes:
            text = ui.TextDisplay(f"### M{mindscape.num}\n{replace_emojis(mindscape.description)}")
            items.extend((text, discord.ui.Separator(visible=False)))
        return items


class ZZZBuildSkillContainer(ui.Container):
    def __init__(self, guide: szgf.ParsedGuide) -> None:
        skills = guide.skills
        super().__init__(
            discord.ui.MediaGallery(discord.MediaGalleryItem(media=guide.character.banner or "")),
            ui.TextDisplay(f"# {get_rarity_emoji(guide)} {guide.character.name} | Gameplay Guide"),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.large),
            *self.build_skills(skills),
        )

    def build_skills(
        self, skills: Sequence[szgf.Skill]
    ) -> list[ui.TextDisplay | discord.ui.Separator]:
        if not skills:
            return [ui.TextDisplay("No skill information available.")]

        items = []
        for skill in skills:
            if skill.demo is not None:
                text = ui.Section(
                    ui.TextDisplay(
                        f"## {skill.title}\n{replace_emojis(skill.description)}\n\n{replace_emojis(skill.explanation)}"
                    ),
                    accessory=discord.ui.Thumbnail(media=skill.demo),
                )
            else:
                text = ui.TextDisplay(
                    f"## {skill.title}\n{replace_emojis(skill.description)}\n\n{replace_emojis(skill.explanation)}"
                )
            items.extend(
                (text, discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large))
            )
        items.pop()  # Remove last separator
        return items


class ZZZBuildTeamContainer(ui.Container):
    def __init__(self, guide: szgf.ParsedGuide) -> None:
        team = guide.team
        if team is None:
            team = szgf.ParsedTeamSection(teams=[], extra_sections=[])
        super().__init__(
            discord.ui.MediaGallery(discord.MediaGalleryItem(media=guide.character.banner or "")),
            ui.TextDisplay(f"# {get_rarity_emoji(guide)} {guide.character.name} | Teams"),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.large),
            *self.build_teams(team),
            *build_extra_sections(team.extra_sections),
        )

    def build_teams(
        self, team_section: szgf.ParsedTeamSection
    ) -> list[ui.TextDisplay | discord.ui.Separator]:
        if not team_section.teams:
            return [ui.TextDisplay("No team information available.")]

        items = []
        for team in team_section.teams:
            members = ", ".join(member.name for member in team.characters)
            text = ui.TextDisplay(f"## {team.name}\nMembers: {members}\n\n{team.description or ''}")
            items.extend(
                (text, discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small))
            )
        items.pop()  # Remove last separator
        return items


class ZZZBuildStatsContainer(ui.Container):
    def __init__(self, guide: szgf.ParsedGuide) -> None:
        stat = guide.stat
        if stat is None:
            stat = szgf.StatSection(
                main_stats=[], sub_stats="", baseline_stats="", extra_sections=[]
            )

        super().__init__(
            discord.ui.MediaGallery(discord.MediaGalleryItem(media=guide.character.banner or "")),
            ui.TextDisplay(
                f"# {get_rarity_emoji(guide)} {guide.character.name} | Recommended Stats"
            ),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.large),
            self.build_main_stats(stat.main_stats),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.large),
            self.build_sub_stats(stat.sub_stats),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.large),
            self.build_baseline_stats(stat.baseline_stats),
            *build_extra_sections(stat.extra_sections),
        )

    def build_main_stats(self, main_stats: list[szgf.DiscMainStatSection]) -> ui.TextDisplay:
        stats_str = "\n".join(
            f"{emojis.ZZZ_DISC_ICON} {stat.pos}: {replace_emojis(stat.stat_priority)}"
            for stat in main_stats
        )
        return ui.TextDisplay(f"### Main Stats Priority\n{stats_str}")

    def build_sub_stats(self, sub_stats: str) -> ui.TextDisplay:
        return ui.TextDisplay(f"### Sub Stats Priority\n{replace_emojis(sub_stats)}")

    def build_baseline_stats(self, baseline_stats: str) -> ui.TextDisplay:
        return ui.TextDisplay(f"### Baseline Stats\n{replace_emojis(baseline_stats)}")


SECTION_CONTAINERS: dict[str, Callable[[szgf.ParsedGuide], ui.Container]] = {
    "skill": ZZZBuildSkillContainer,
    "weapon": ZZZBuildWeaponContainer,
    "disc": ZZZBuildDiscContainer,
    "stats": ZZZBuildStatsContainer,
    "mindscape": ZZZBuildSkillMindscapeContainer,
    "team": ZZZBuildTeamContainer,
}


class ZZZBuildContainer(ui.Container):
    def __init__(self, guide: szgf.ParsedGuide) -> None:
        super().__init__(
            discord.ui.MediaGallery(discord.MediaGalleryItem(media=guide.character.banner or "")),
            ui.TextDisplay(f"# {get_rarity_emoji(guide)} {guide.character.name} | Agent Guide"),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            discord.ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small),
            ui.TextDisplay(
                replace_emojis(
                    f"{guide.description}\n\nAuthor: {guide.author}\nLast Updated: {guide.last_updated}"
                )
            ),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large),
            ui.Section(
                ui.TextDisplay(
                    f"## {emojis.ZZZ_GUIDE_SKILL_TYPE_EMOJIS['chain']} Agent Gameplay Guide"
                ),
                accessory=ContainerButton("View", "skill"),
            ),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large),
            ui.Section(
                ui.TextDisplay(f"## {emojis.ZZZ_WENGINE_ICON} Best W-Engines"),
                accessory=ContainerButton("View", "weapon"),
            ),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large),
            ui.Section(
                ui.TextDisplay(f"## {emojis.ZZZ_DISC_ICON} Drive Disc Sets"),
                accessory=ContainerButton("View", "disc"),
            ),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large),
            ui.Section(
                ui.TextDisplay(f"## {emojis.ZZZ_STAT_EMOJIS['hp']} Recommended Stats"),
                accessory=ContainerButton("View", "stats"),
            ),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large),
            ui.Section(
                ui.TextDisplay(f"## {emojis.ZZZ_SKILL_TYPE_CORE} Ability & Mindscape Priority"),
                accessory=ContainerButton("View", "mindscape"),
            ),
            discord.ui.Separator(visible=True, spacing=discord.SeparatorSpacing.large),
            ui.Section(
                ui.TextDisplay(f"## {emojis.ZZZ_CHARACTER_ICON} Team Building Guide"),
                accessory=ContainerButton("View", "team"),
            ),
        )
        set_guide_color(guide, self)


class ZZZBuildMenuButton(ui.Button["ZZZBuildView"]):
    def __init__(self) -> None:
        super().__init__(
            emoji=emojis.LEFT, style=discord.ButtonStyle.secondary, custom_id="zzz_build_menu"
        )

    async def callback(self, i: Interaction) -> None:
        # Rendering removes this item from the view, which unsets self.view
        view = self.view
        view.state.section = None
        view.render()
        await i.response.edit_message(view=view)


class ContributeButton(ui.Button):
    def __init__(self) -> None:
        super().__init__(label="Contribute", url="https://szgf.seria.moe/")


def get_guides(client: HoyoBuddy) -> dict[str, szgf.ParsedGuide]:
    return cast("Any", client.get_cog("Build")).guides


class ZZZBuildState(ui.SessionState):
    character_id: str
    section: str | None = None
    """Key in SECTION_CONTAINERS of the section shown instead of the menu."""


class ZZZBuildView(ui.SessionView[ZZZBuildState]):
    kind = "zzz_build"
    state_model = ZZZBuildState

    def __init__(
        self,
        guide: szgf.ParsedGuide,
        state: ZZZBuildState,
        *,
        author: User,
        locale: Locale,
        sid: str | None = None,
    ) -> None:
        super().__init__(state, sid=sid, author=author, locale=locale)
        self.guide = guide
        self.render()

    @classmethod
    async def restore(cls, sid: str, state: ZZZBuildState, i: Interaction) -> ZZZBuildView | None:
        guide = get_guides(i.client).get(state.character_id)
        if guide is None:
            return None
        return cls(guide, state, author=i.user, locale=await get_locale(i), sid=sid)

    def render(self) -> None:
        self.clear_items()
        if self.state.section is None:
            self.add_item(ZZZBuildContainer(self.guide))
            self.add_item(ui.ActionRow(ContributeButton()))
            return

        container = SECTION_CONTAINERS[self.state.section](self.guide)
        set_guide_color(self.guide, container)
        self.add_item(container)
        self.add_item(ui.ActionRow(ZZZBuildMenuButton()))

    async def start(self, i: Interaction) -> None:
        await self.save(i)
        self.message = await i.followup.send(view=self, wait=True)
