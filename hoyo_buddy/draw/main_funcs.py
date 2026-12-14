from __future__ import annotations

import asyncio
import contextlib
import functools
from typing import TYPE_CHECKING, Literal, NamedTuple, cast

import ambr
import hakushin
import hb_data
import sentry_sdk
from discord import File

from hoyo_buddy.constants import (
    ANIMATED_CARD_METHOD,
    ANIMATED_CARD_QUALITY,
    ANIMATED_CARD_SCALE,
    ANIMATED_TEAM_CARD_SCALE,
    DRAW_TRANSACTION_OP,
    HSR_DEFAULT_ART_URL,
    TRAVELER_IDS,
    ZZZ_TEAM_IMAGE_OVERRIDES,
    get_hl_disc_substats,
)
from hoyo_buddy.db.models import JSONFile
from hoyo_buddy.draw import funcs
from hoyo_buddy.draw.animation import frame_animation
from hoyo_buddy.draw.card_data import ASSET_PATH, CARD_DATA
from hoyo_buddy.draw.funcs.hoyo.hsr.common import get_ex_eidolon_icon
from hoyo_buddy.enums import Game
from hoyo_buddy.hoyo.clients.yatta import YattaAPIClient
from hoyo_buddy.models import (
    AgentNameData,
    CustomAnimation,
    SingleBlock,
    UnownedGICharacter,
    UnownedHSRCharacter,
    ZZZDrawData,
)
from hoyo_buddy.utils import get_static_img_path

from .static import ZZZ_V2_GAME_RECORD, download_images

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from io import BytesIO
    from pathlib import Path

    import enka
    import genshin
    from genshin.models import (
        FullBattlesuit,
        ImgTheaterData,
        LunarArcanaCollection,
        PartialGenshinUserStats,
        SpiralAbyss,
        StarRailAPCShadow,
        StarRailChallenge,
        StarRailChallengeSeason,
        StarRailNote,
        StarRailPureFiction,
        ZZZAgentUpgradeGuide,
        ZZZBaseBangboo,
        ZZZFullAgent,
        ZZZNotes,
        ZZZPartialAgent,
    )

    from hoyo_buddy.models import (
        DoubleBlock,
        DrawInput,
        FarmData,
        HoyolabGICharacter,
        HoyolabHSRCharacter,
        ItemWithDescription,
        ItemWithTrailing,
        Reward,
        UnownedZZZCharacter,
        ZZZEnkaCharacter,
    )
    from hoyo_buddy.models.draw import SpineData, ZZZTemp1CardData
    from hoyo_buddy.models.gacha_summary import GachaSummary
    from hoyo_buddy.types import HardChallengeMode


ZZZ_ANIMATION_MASKS = {
    1: "zzz-build-card/card_base1.png",  # The art area is the whole card
    3: "zzz-team-card/chara_img.png",
    4: "zzz-build-card4/img_mask.png",
}
"""ZZZ build card templates' image masks, by the templates that support animations."""

TEAM_ANIMATION_MASKS = {
    Game.GENSHIN: "gi-team-card/img_mask.png",
    Game.STARRAIL: "hsr-team-card/img_mask.png",
    Game.ZZZ: "zzz-team-card/chara_img.png",
}
TEAM_SPINE_FOCUS: dict[Game, tuple[int, int]] = {
    # The build cards' art areas are taller than the masks, with the head near the top
    Game.GENSHIN: (50, 0),
    Game.STARRAIL: (50, 0),
}
"""Focus of pre-rendered animations, cropped to build cards' art areas, in team cards' image
masks, see frame_animation. ZZZ's are per agent, see CardDataManager.zzz_team_focus."""


class Animation(NamedTuple):
    path: Path
    offset: tuple[int, int]
    """The animation's uncropped top-left in the card's image mask."""
    quality: int
    method: int


async def run_draw[*Ts, T](draw_input: DrawInput, func: Callable[[*Ts], T], *args: *Ts) -> T:
    """Run a draw function in the draw executor, timed as a Sentry transaction.

    The transaction also covers waiting for a free worker and pickling the arguments and result.
    """
    target = func.func if isinstance(func, functools.partial) else func
    name = getattr(target, "__qualname__", type(target).__qualname__)
    with sentry_sdk.start_transaction(op=DRAW_TRANSACTION_OP, name=name):
        return await draw_input.loop.run_in_executor(draw_input.executor, func, *args)


async def resolve_animation(
    draw_input: DrawInput,
    animation: SpineData | CustomAnimation,
    *,
    mask: str,
    card_scale: float = ANIMATED_CARD_SCALE,
) -> Animation:
    """Get a pre-rendered animation, or frame a custom one in the card's image mask.

    Args:
        draw_input: The draw input.
        animation: The downloaded animation.
        mask: The card's image mask, relative to the assets folder.
        card_scale: Scale of the animated card relative to the static card.
    """
    path = get_static_img_path(animation.url)
    if isinstance(animation, CustomAnimation):
        frame = functools.partial(
            frame_animation,
            path,
            ASSET_PATH / mask,
            zoom=animation.zoom,
            focus=(animation.focus_x, animation.focus_y),
            card_scale=card_scale,
        )
        path, offset = await run_draw(draw_input, frame)
        return Animation(path, offset, ANIMATED_CARD_QUALITY, ANIMATED_CARD_METHOD)
    return Animation(path, (animation.x, animation.y), animation.quality, animation.method)


async def resolve_team_animations[K: str | int](
    draw_input: DrawInput, animations: Mapping[K, SpineData | CustomAnimation], *, game: Game
) -> dict[K, tuple[Path, tuple[int, int]]]:
    """Frame animations in a team card's image masks at ANIMATED_TEAM_CARD_SCALE, pre-rendered
    ones by TEAM_SPINE_FOCUS.

    Returns:
        The framed animations' paths and uncropped top-lefts in the mask, by character ID.
    """
    framed = []
    for character_id, animation in animations.items():
        custom = animation
        if not isinstance(animation, CustomAnimation):
            if game is Game.ZZZ:
                # The art area is the whole card, so the mask shows a slice of the agent
                focus = (CARD_DATA.zzz_team_focus(int(character_id)).animation, 50)
            else:
                focus = TEAM_SPINE_FOCUS[game]
            custom = CustomAnimation(
                url=animation.url, zoom=100, focus_x=focus[0], focus_y=focus[1]
            )
        framed.append(
            resolve_animation(
                draw_input,
                custom,
                mask=TEAM_ANIMATION_MASKS[game],
                card_scale=ANIMATED_TEAM_CARD_SCALE,
            )
        )

    results = await asyncio.gather(*framed)
    return {
        character_id: (result.path, result.offset)
        for character_id, result in zip(animations, results, strict=True)
    }


async def draw_item_list_card(
    draw_input: DrawInput, items: list[ItemWithDescription] | list[ItemWithTrailing]
) -> File:
    await download_images(
        [item.icon for item in items if item.icon is not None], draw_input.session
    )
    buffer = await run_draw(
        draw_input, funcs.draw_item_list, items, draw_input.dark_mode, draw_input.locale
    )
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_checkin_card(draw_input: DrawInput, rewards: list[Reward]) -> BytesIO:
    await download_images([r.icon for r in rewards], draw_input.session)
    return await run_draw(draw_input, funcs.draw_checkin_card, rewards, draw_input.dark_mode)


async def draw_hsr_build_card(
    draw_input: DrawInput,
    character: enka.hsr.Character | HoyolabHSRCharacter,
    image_url: str,
    primary_hex: str,
    *,
    template: Literal[1, 2],
    animation: SpineData | CustomAnimation | None,
    uid: int | None,
    show_substat_rolls: bool,
    show_substat_breakdown: bool,
) -> BytesIO:
    urls: list[str] = []
    urls.append(image_url)
    urls.extend(trace.icon for trace in character.traces)
    urls.extend(relic.icon for relic in character.relics)

    if character.light_cone is not None:
        if template == 2:
            urls.append(character.light_cone.icon.item)
        else:
            urls.append(character.light_cone.icon.image)

    if template == 2:
        urls.extend(e.icon for e in character.eidolons)
    if (ex_eidolon_icon := get_ex_eidolon_icon(character)) is not None:
        urls.append(ex_eidolon_icon)
    if animation is not None:
        urls.append(animation.url)

    await download_images(urls, draw_input.session)

    if template == 1:
        if animation is not None:
            anim = await resolve_animation(
                draw_input, animation, mask="hsr-build-card/img/mask.png"
            )
            return await run_draw(
                draw_input,
                funcs.hsr.draw_animated_hsr_build_card,
                character,
                draw_input.locale,
                draw_input.dark_mode,
                image_url,
                primary_hex,
                anim.path,
                anim.offset,
                anim.quality,
                anim.method,
                uid,
                show_substat_rolls,
                show_substat_breakdown,
            )
        return await run_draw(
            draw_input,
            funcs.hsr.draw_hsr_build_card,
            character,
            draw_input.locale,
            draw_input.dark_mode,
            image_url,
            primary_hex,
            uid,
            show_substat_rolls,
            show_substat_breakdown,
        )

    async with YattaAPIClient(session=draw_input.session) as api:
        yatta_character = await api.fetch_character_detail(int(character.id))
        en_name = yatta_character.name

    card = funcs.hsr.HSRBuildCard2(
        character,
        locale=draw_input.locale,
        dark_mode=draw_input.dark_mode,
        image_url=image_url,
        en_name=en_name,
        uid=uid,
        show_substat_rolls=show_substat_rolls,
        show_substat_breakdown=show_substat_breakdown,
    )
    if animation is not None:
        anim = await resolve_animation(draw_input, animation, mask="hsr-build-card2/image_mask.png")
        draw = functools.partial(
            card.draw_animated, anim.path, anim.offset, quality=anim.quality, method=anim.method
        )
        return await run_draw(draw_input, draw)
    return await run_draw(draw_input, card.draw)


async def draw_hsr_notes_card(draw_input: DrawInput, notes: StarRailNote) -> BytesIO:
    return await run_draw(
        draw_input, funcs.hsr.draw_hsr_notes_card, notes, draw_input.locale, draw_input.dark_mode
    )


async def draw_gi_build_card(
    draw_input: DrawInput,
    character: enka.gi.Character | HoyolabGICharacter,
    *,
    image_url: str,
    zoom: float,
    template: Literal[1, 2],
    top_crop: bool,
    rank: str | None,
    animation: SpineData | CustomAnimation | None,
    uid: int | None,
    show_substat_rolls: bool,
    show_substat_breakdown: bool,
) -> BytesIO:
    urls: list[str] = [image_url, character.weapon.icon, character.icon.gacha]
    urls.extend(artifact.icon for artifact in character.artifacts)
    urls.extend(talent.icon for talent in character.talents)
    urls.extend(const.icon for const in character.constellations)
    if animation is not None:
        urls.append(animation.url)

    if template == 2:
        async with ambr.AmbrAPI(session=draw_input.session) as api:
            characters = await api.fetch_characters()
            ambr_char = next((char for char in characters if str(character.id) in char.id), None)
            if ambr_char is None:
                msg = f"Character {character.id} not found in Amber's database."
                raise ValueError(msg)

        await download_images(urls, draw_input.session)
        card = funcs.genshin.GITempTwoBuildCard(
            locale=draw_input.locale,
            character=character,
            zoom=zoom,
            dark_mode=draw_input.dark_mode,
            character_image=image_url,
            english_name=ambr_char.name,
            top_crop=top_crop,
            rank=rank,
            uid=uid,
            show_substat_rolls=show_substat_rolls,
            show_substat_breakdown=show_substat_breakdown,
        )
        draw = card.draw
        if animation is not None:
            anim = await resolve_animation(
                draw_input, animation, mask="gi-build-card2/img_mask.png"
            )
            draw = functools.partial(
                card.draw_animated, anim.path, anim.offset, quality=anim.quality, method=anim.method
            )
        buffer = await run_draw(draw_input, draw)
    elif animation is not None:
        await download_images(urls, draw_input.session)
        anim = await resolve_animation(draw_input, animation, mask="gi-build-card/mask.png")
        buffer = await run_draw(
            draw_input,
            funcs.genshin.draw_animated_genshin_card,
            draw_input.locale,
            draw_input.dark_mode,
            character,
            image_url,
            zoom,
            rank,
            uid,
            show_substat_rolls,
            show_substat_breakdown,
            anim.path,
            anim.offset,
            anim.quality,
            anim.method,
        )
    else:
        await download_images(urls, draw_input.session)
        buffer = await run_draw(
            draw_input,
            funcs.genshin.draw_genshin_card,
            draw_input.locale,
            draw_input.dark_mode,
            character,
            image_url,
            zoom,
            rank,
            uid,
            show_substat_rolls,
            show_substat_breakdown,
        )
    return buffer


async def draw_gi_notes_card(draw_input: DrawInput, notes: genshin.models.Notes) -> BytesIO:
    await download_images(
        [exped.character_icon for exped in notes.expeditions], session=draw_input.session
    )
    return await run_draw(
        draw_input,
        funcs.genshin.draw_genshin_notes_card,
        notes,
        draw_input.locale,
        draw_input.dark_mode,
    )


async def draw_farm_card(draw_input: DrawInput, farm_data: list[FarmData]) -> File:
    image_urls = (
        [r.icon for data in farm_data for r in data.domain.rewards]
        + [c.icon for data in farm_data for c in data.characters]
        + [w.icon for data in farm_data for w in data.weapons]
    )
    await download_images(image_urls, session=draw_input.session)
    buffer = await run_draw(
        draw_input, funcs.draw_farm_card, farm_data, draw_input.locale, draw_input.dark_mode
    )
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_gi_characters_card(
    draw_input: DrawInput,
    characters: Sequence[genshin.models.GenshinDetailCharacter | UnownedGICharacter],
    *,
    pc_icons: dict[str, str],
    talent_orders: dict[str, list[int]],
) -> File:
    urls: list[str] = [c.weapon.icon for c in characters if not isinstance(c, UnownedGICharacter)]
    urls.extend(pc_icons[str(c.id)] for c in characters if str(c.id) in pc_icons)

    await download_images(urls, draw_input.session)
    buffer = await run_draw(
        draw_input,
        funcs.genshin.draw_character_card,
        characters,
        pc_icons,
        talent_orders,
        draw_input.dark_mode,
        draw_input.locale,
    )
    buffer.seek(0)

    return File(buffer, filename=draw_input.filename)


async def draw_hsr_characters_card(
    draw_input: DrawInput,
    characters: Sequence[genshin.models.StarRailDetailCharacter | UnownedHSRCharacter],
    pc_icons: dict[str, str],
) -> File:
    urls: list[str] = []
    for c in characters:
        if isinstance(c, UnownedHSRCharacter) or c.equip is None:
            continue
        urls.append(c.equip.icon)
    urls.extend(pc_icons[str(c.id)] for c in characters if str(c.id) in pc_icons)

    await download_images(urls, draw_input.session)
    buffer = await run_draw(
        draw_input,
        funcs.hsr.draw_character_card,
        characters,
        pc_icons,
        draw_input.dark_mode,
        draw_input.locale,
    )
    buffer.seek(0)

    return File(buffer, filename=draw_input.filename)


async def draw_spiral_abyss_card(
    draw_input: DrawInput,
    abyss: SpiralAbyss,
    characters: Sequence[genshin.models.Character],
    uid: int | None,
) -> File:
    async with ambr.AmbrAPI(session=draw_input.session) as api:
        character_icons = {
            character.id.split("-")[0]: character.icon for character in await api.fetch_characters()
        }

    character_ranks = {char.id: char.constellation for char in characters}
    urls = [
        character_icons[str(chara.id)]
        for floor in abyss.floors
        for chamber in floor.chambers
        for battle in chamber.battles
        for chara in battle.characters
    ]
    with contextlib.suppress(IndexError):
        urls.extend(
            character_icons[str(chara.id)]
            for chara in (
                abyss.ranks.most_bursts_used[0],
                abyss.ranks.most_damage_taken[0],
                abyss.ranks.most_kills[0],
                abyss.ranks.most_skills_used[0],
                abyss.ranks.strongest_strike[0],
            )
        )
    await download_images(urls, draw_input.session)

    traveler = next((c for c in characters if c.id in TRAVELER_IDS), None)
    card = funcs.genshin.SpiralAbyssCard(
        abyss,
        locale=draw_input.locale,
        character_icons=character_icons,
        character_ranks=character_ranks,
        traveler_element=traveler.element if traveler is not None else None,
        uid=uid,
    )
    buffer = await run_draw(draw_input, card.draw)
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_exploration_card(draw_input: DrawInput, user: PartialGenshinUserStats) -> BytesIO:
    return await run_draw(
        draw_input,
        funcs.genshin.ExplorationCard(user, draw_input.dark_mode, draw_input.locale).draw,
    )


async def draw_moc_card(
    draw_input: DrawInput, data: StarRailChallenge, season: StarRailChallengeSeason, uid: int | None
) -> File:
    for floor in data.floors:
        node_1_avatars = floor.node_1.avatars if floor.node_1 is not None else []
        node_2_avatars = floor.node_2.avatars if floor.node_2 is not None else []
        node_3_avatars = floor.node_3.avatars if floor.node_3 is not None else []
        icons = [chara.icon for chara in node_1_avatars + node_2_avatars + node_3_avatars]
        await download_images(icons, draw_input.session)

    buffer = await run_draw(
        draw_input, funcs.hsr.moc.MOCCard(data, season, draw_input.locale, uid).draw
    )
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_pure_fiction_card(
    draw_input: DrawInput,
    data: StarRailPureFiction,
    season: StarRailChallengeSeason,
    uid: int | None,
) -> File:
    for floor in data.floors:
        node_1_avatars = floor.node_1.avatars if floor.node_1 is not None else []
        node_2_avatars = floor.node_2.avatars if floor.node_2 is not None else []
        node_3_avatars = floor.node_3.avatars if floor.node_3 is not None else []
        icons = [chara.icon for chara in node_1_avatars + node_2_avatars + node_3_avatars]
        await download_images(icons, draw_input.session)

    buffer = await run_draw(
        draw_input,
        funcs.hsr.pure_fiction.PureFictionCard(data, season, draw_input.locale, uid).draw,
    )
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_apc_shadow_card(
    draw_input: DrawInput, data: StarRailAPCShadow, season: StarRailChallengeSeason, uid: int | None
) -> File:
    for floor in data.floors:
        node_1_avatars = floor.node_1.avatars if floor.node_1 is not None else []
        node_2_avatars = floor.node_2.avatars if floor.node_2 is not None else []
        node_3_avatars = floor.node_3.avatars if floor.node_3 is not None else []
        icons = [chara.icon for chara in node_1_avatars + node_2_avatars + node_3_avatars]
        await download_images(icons, draw_input.session)

    buffer = await run_draw(
        draw_input, funcs.hsr.apc_shadow.APCShadowCard(data, season, draw_input.locale, uid).draw
    )
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_img_theater_card(
    draw_input: DrawInput,
    data: ImgTheaterData,
    chara_consts: dict[int, int],
    traveler_element: str | None,
    uid: int | None,
) -> File:
    async with ambr.AmbrAPI(session=draw_input.session) as api:
        character_icons = {
            character.id.split("-")[0]: character.icon for character in await api.fetch_characters()
        }

    icons: list[str] = []

    if hasattr(data, "battle_stats") and data.battle_stats is not None:
        characters = (
            data.battle_stats.max_damage_character,
            data.battle_stats.max_defeat_character,
            data.battle_stats.max_take_damage_character,
        )
        icons.extend(
            character_icons.get(str(chara.id), "") for chara in characters if chara is not None
        )

    for act in data.acts:
        icons.extend(character_icons.get(str(chara.id), "") for chara in act.characters)

    await download_images(icons, draw_input.session)

    buffer = await run_draw(
        draw_input,
        funcs.genshin.ImgTheaterCard(
            data, chara_consts, character_icons, draw_input.locale, traveler_element, uid
        ).draw,
    )

    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_lunar_arcana_card(draw_input: DrawInput, collection: LunarArcanaCollection) -> File:
    await download_images(
        [card.icon for card in collection.cards if card.unlocked], draw_input.session
    )

    buffer = await run_draw(
        draw_input, funcs.genshin.LunarArcanaCollectionCard(collection, draw_input.locale).draw
    )

    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_zzz_notes_card(draw_input: DrawInput, notes: ZZZNotes) -> BytesIO:
    return await run_draw(
        draw_input, funcs.zzz.draw_zzz_notes, notes, draw_input.locale, draw_input.dark_mode
    )


def _get_images_path(template: Literal[1, 2], *, use_m3_art: bool) -> str:
    if template == 2:
        return "zzz_m3_cinema_art.json" if use_m3_art else "zzz_m6_cinema_art.json"
    return "zzz_images.json"


def _build_zzz_agent_images(
    data_characters: Sequence[hb_data.zzz.Character], template: Literal[1, 2], *, use_m3_art: bool
) -> dict[int, str]:
    if template == 2:
        return {
            char.id: char.phase_2_cinema_art if use_m3_art else char.phase_3_cinema_art
            for char in data_characters
        }
    agent_images = {char.id: char.image for char in data_characters}
    agent_images.update({skin.id: skin.image for char in data_characters for skin in char.skins})
    return agent_images


async def fetch_zzz_agent_images(
    template: Literal[1, 2], *, use_m3_art: bool = False
) -> dict[int, str]:
    """Fetch the official agent art used by ZZZ templates 1 and 2 and cache it."""
    async with hb_data.ZZZClient() as client:
        agent_images = _build_zzz_agent_images(
            client.get_characters(), template, use_m3_art=use_m3_art
        )

    await JSONFile.write(_get_images_path(template, use_m3_art=use_m3_art), agent_images)
    return agent_images


async def fetch_zzz_draw_data(
    agents: Sequence[ZZZFullAgent | ZZZEnkaCharacter],
    *,
    template: Literal[1, 2, 3, 4],
    use_m3_art: bool = False,
) -> ZZZDrawData:
    name_datas_path = "zzz_name_data.json"
    name_datas: dict[int, dict[str, str]] = await JSONFile.read(name_datas_path, int_key=True)

    disc_icons_path = "zzz_disc_icons.json"
    disc_icons: dict[int, str] = await JSONFile.read(disc_icons_path, int_key=True)

    agent_images: dict[int, str] = {}
    if template in {1, 2}:
        template = cast("Literal[1, 2]", template)
        agent_images_path = _get_images_path(template, use_m3_art=use_m3_art)
        agent_images = await JSONFile.read(agent_images_path, int_key=True)
    else:  # 3, 4
        agent_images = {
            agent.id: ZZZ_TEAM_IMAGE_OVERRIDES.get(
                f"{agent.id}_{agent.outfit_id}" if agent.outfit_id is not None else str(agent.id),
                ZZZ_TEAM_IMAGE_OVERRIDES.get(str(agent.id), agent.banner_icon),
            )
            for agent in agents
        }

    fetch_name_data = False
    fetch_disc_icons = False
    fetch_agent_images = False

    for agent in agents:
        if (
            agent.id not in name_datas
            or "Avatar_" in name_datas[agent.id].get("short_name", "")
            or "Avatar_" in name_datas[agent.id].get("full_name", "")
        ):
            fetch_name_data = True

        if agent.id not in agent_images or (
            template == 1 and agent.outfit_id is not None and agent.outfit_id not in agent_images
        ):
            fetch_agent_images = True

        for disc in agent.discs:
            if disc.id not in disc_icons:
                fetch_disc_icons = True

    if not fetch_name_data and not fetch_disc_icons and not fetch_agent_images:
        return ZZZDrawData(
            name_data={k: AgentNameData(**v) for k, v in name_datas.items()},
            disc_icons=disc_icons,
            agent_images=agent_images,
        )

    async with hb_data.ZZZClient() as client:
        data_characters = client.get_characters()
        data_drive_discs = client.get_drive_discs()

        # Fetch name data
        name_datas.update(
            {
                char.id: {"short_name": char.name, "full_name": char.full_name}
                for char in data_characters
            }
        )
        await JSONFile.write(name_datas_path, name_datas)

        # Fetch agent images
        await JSONFile.write(
            "zzz_m3_cinema_art.json", {char.id: char.phase_2_cinema_art for char in data_characters}
        )
        await JSONFile.write(
            "zzz_m6_cinema_art.json", {char.id: char.phase_3_cinema_art for char in data_characters}
        )
        await JSONFile.write(
            "zzz_images.json",
            {char.id: char.image for char in data_characters}
            | {skin.id: skin.image for char in data_characters for skin in char.skins},
        )

        # Fetch disc icons
        for agent in agents:
            for disc in agent.discs:
                disc_item = next(
                    (d_disc for d_disc in data_drive_discs if d_disc.id == disc.id), None
                )
                if disc_item is None:
                    continue
                disc_icons[disc.id] = disc_item.icon

        await JSONFile.write(disc_icons_path, disc_icons)

    return ZZZDrawData(
        name_data={k: AgentNameData(**v) for k, v in name_datas.items()},
        disc_icons=disc_icons,
        agent_images=agent_images,
    )


def _get_zzz_agent_image(
    agent: ZZZFullAgent | ZZZEnkaCharacter,
    draw_data: ZZZDrawData,
    *,
    template: Literal[1, 2, 3, 4],
    custom_image: str | None,
) -> str:
    if template == 1:
        return draw_data.agent_images.get(agent.outfit_id or agent.id, "")
    if template == 2:
        return draw_data.agent_images.get(agent.id, "")
    return custom_image or draw_data.agent_images.get(agent.id, "")


async def draw_zzz_build_card(
    draw_input: DrawInput,
    agent: ZZZFullAgent | ZZZEnkaCharacter,
    *,
    card_data: ZZZTemp1CardData,
    custom_color: str | None,
    custom_image: str | None,
    template: Literal[1, 2, 3, 4],
    show_substat_rolls: bool,
    show_substat_breakdown: bool,
    agent_special_stat_map: dict[str, list[int]],
    hl_substats: list[int] | None,
    hl_special_stats: bool,
    use_m3_art: bool,
    animation: SpineData | CustomAnimation | None,
    uid: int | None,
) -> BytesIO:
    draw_data = await fetch_zzz_draw_data([agent], template=template, use_m3_art=use_m3_art)
    image = _get_zzz_agent_image(agent, draw_data, template=template, custom_image=custom_image)

    if not image:
        async with hb_data.ZZZClient() as client:
            await client.download(force=True)
        draw_data = await fetch_zzz_draw_data([agent], template=template, use_m3_art=use_m3_art)
        image = _get_zzz_agent_image(agent, draw_data, template=template, custom_image=custom_image)

    urls: list[str] = [image]
    urls.extend(draw_data.disc_icons.values())
    if agent.w_engine is not None:
        urls.append(agent.w_engine.icon)
    if animation is not None:
        urls.append(animation.url)

    agent_special_stats = agent_special_stat_map.get(str(agent.id), [])
    hl_substats = get_hl_disc_substats(hl_substats, agent_special_stats)
    await download_images(urls, draw_input.session)

    if template == 3:
        card = funcs.zzz.ZZZTeamCard(
            locale=draw_input.locale,
            agents=[agent],
            agent_colors={agent.id: custom_color or card_data.color},
            agent_images={agent.id: image},
            agent_image_focuses={
                agent.id: 50
                if custom_image
                else CARD_DATA.zzz_team_focus(agent.id, agent.outfit_id).image
            },
            name_datas=draw_data.name_data,
            disc_icons=draw_data.disc_icons,
            show_substat_rolls={agent.id: show_substat_rolls},
            agent_special_stat_map=agent_special_stat_map,
            hl_special_stats={agent.id: hl_special_stats},
            agent_hl_substat_map={agent.id: hl_substats},
            uid=uid,
            show_substat_breakdown=show_substat_breakdown,
        )
    elif template == 4:
        card = funcs.zzz.ZZZAgentCard4(
            agent,
            locale=draw_input.locale,
            name_data=draw_data.name_data.get(agent.id),
            image_url=image,
            disc_icons=draw_data.disc_icons,
            color=custom_color or card_data.color,
            show_substat_rolls=show_substat_rolls,
            show_substat_breakdown=show_substat_breakdown,
            agent_special_stats=agent_special_stats,
            hl_substats=hl_substats,
            hl_special_stats=hl_special_stats,
            uid=uid,
        )
    else:
        card = funcs.zzz.ZZZAgentCard(
            agent,
            locale=draw_input.locale,
            name_data=draw_data.name_data.get(agent.id),
            image_url=image,
            card_data=card_data,
            disc_icons=draw_data.disc_icons,
            color=custom_color,
            template=template,
            show_substat_rolls=show_substat_rolls,
            show_substat_breakdown=show_substat_breakdown,
            agent_special_stats=agent_special_stats,
            hl_special_stats=hl_special_stats,
            hl_substats=hl_substats,
            uid=uid,
        )

    if animation is not None and template in ZZZ_ANIMATION_MASKS:
        anim = await resolve_animation(draw_input, animation, mask=ZZZ_ANIMATION_MASKS[template])
        draw = functools.partial(
            card.draw_animated, anim.path, anim.offset, quality=anim.quality, method=anim.method
        )
        return await run_draw(draw_input, draw)
    return await run_draw(draw_input, card.draw)


async def draw_zzz_characters_card(
    draw_input: DrawInput,
    agents: Sequence[ZZZPartialAgent | UnownedZZZCharacter],
    guides: dict[int, ZZZAgentUpgradeGuide],
) -> File:
    urls = [agent.banner_icon for agent in agents]
    urls.extend(guide.weapon.icon for guide in guides.values() if guide.weapon is not None)

    await download_images(urls, draw_input.session)
    buffer = await run_draw(
        draw_input,
        funcs.zzz.draw_big_agent_card,
        agents,
        guides,
        draw_input.dark_mode,
        draw_input.locale,
    )
    buffer.seek(0)

    return File(buffer, filename=draw_input.filename)


async def draw_zzz_bangboos_card(draw_input: DrawInput, bangboos: Sequence[ZZZBaseBangboo]) -> File:
    await download_images([bangboo.icon for bangboo in bangboos], draw_input.session)
    buffer = await run_draw(
        draw_input,
        funcs.zzz.draw_big_bangboo_card,
        bangboos,
        draw_input.dark_mode,
        draw_input.locale,
    )
    buffer.seek(0)

    return File(buffer, filename=draw_input.filename)


async def draw_honkai_suits_card(draw_input: DrawInput, suits: Sequence[FullBattlesuit]) -> File:
    urls: list[str] = []
    for suit in suits:
        urls.extend((suit.tall_icon.replace(" ", ""), suit.weapon.icon))
        urls.extend(stig.icon for stig in suit.stigmata)

    await download_images(urls, draw_input.session, ignore_error=True)

    buffer = await run_draw(
        draw_input,
        funcs.hoyo.honkai.draw_big_suit_card,
        suits,
        draw_input.locale,
        draw_input.dark_mode,
    )
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_zzz_team_card(
    draw_input: DrawInput,
    agents: Sequence[ZZZFullAgent | ZZZEnkaCharacter],
    agent_colors: dict[int, str],
    agent_custom_images: dict[int, str],
    agent_image_focuses: dict[int, int],
    show_substat_rolls: dict[int, bool],
    agent_special_stat_map: dict[str, list[int]],
    agent_hl_substat_map: dict[int, list[int] | None],
    hl_special_stats: dict[int, bool],
    animations: Mapping[int, SpineData | CustomAnimation],
) -> BytesIO:
    draw_data = await fetch_zzz_draw_data(agents, template=3)

    urls = list(agent_custom_images.values())
    urls.extend(agent.w_engine.icon for agent in agents if agent.w_engine is not None)
    urls.extend(draw_data.disc_icons.values())
    urls.extend(animation.url for animation in animations.values())
    await download_images(urls, draw_input.session)

    card = funcs.zzz.ZZZTeamCard(
        locale=draw_input.locale,
        agents=agents,
        agent_colors=agent_colors,
        agent_images=agent_custom_images,
        agent_image_focuses=agent_image_focuses,
        name_datas=draw_data.name_data,
        disc_icons=draw_data.disc_icons,
        show_substat_rolls=show_substat_rolls,
        agent_special_stat_map=agent_special_stat_map,
        hl_special_stats=hl_special_stats,
        agent_hl_substat_map={
            agent_id: get_hl_disc_substats(hl, agent_special_stat_map.get(str(agent_id), []))
            for agent_id, hl in agent_hl_substat_map.items()
        },
        uid=None,
    )
    if animations:
        framed = await resolve_team_animations(draw_input, animations, game=Game.ZZZ)
        return await run_draw(draw_input, card.draw_animated_team, framed)
    return await run_draw(draw_input, card.draw)


async def draw_hsr_team_card(
    draw_input: DrawInput,
    characters: Sequence[HoyolabHSRCharacter | enka.hsr.Character],
    character_images: dict[str, str],
    character_colors: dict[str, str],
    show_substat_rolls: dict[str, bool],
    animations: Mapping[str, SpineData | CustomAnimation],
) -> BytesIO:
    urls: list[str] = list(character_images.values())
    for character in characters:
        if character.light_cone is not None:
            urls.append(character.light_cone.icon.image)

        urls.extend(trace.icon for trace in character.traces)
        urls.extend(relic.icon for relic in character.relics)
        if (ex_eidolon_icon := get_ex_eidolon_icon(character)) is not None:
            urls.append(ex_eidolon_icon)
    urls.extend(animation.url for animation in animations.values())

    await download_images(urls, draw_input.session)

    card = funcs.hsr.HSRTeamCard(
        locale=draw_input.locale,
        characters=characters,
        character_images=character_images,
        character_colors=character_colors,
        show_substat_rolls=show_substat_rolls,
    )
    if animations:
        framed = await resolve_team_animations(draw_input, animations, game=Game.STARRAIL)
        return await run_draw(draw_input, card.draw_animated, framed)
    return await run_draw(draw_input, card.draw)


async def draw_gi_team_card(
    draw_input: DrawInput,
    characters: Sequence[enka.gi.Character | HoyolabGICharacter],
    character_images: dict[str, str],
    show_substat_rolls: dict[str, bool],
    animations: Mapping[str, SpineData | CustomAnimation],
) -> BytesIO:
    urls: list[str] = list(character_images.values())
    for character in characters:
        urls.extend(talent.icon for talent in character.talents)
        urls.extend(const.icon for const in character.constellations)
        urls.extend(artifact.icon for artifact in character.artifacts)
        urls.append(character.weapon.icon)
    urls.extend(animation.url for animation in animations.values())

    await download_images(urls, draw_input.session)

    card = funcs.genshin.GITeamCard(
        locale=draw_input.locale,
        dark_mode=draw_input.dark_mode,
        characters=characters,
        character_images=character_images,
        show_substat_rolls=show_substat_rolls,
    )
    if animations:
        framed = await resolve_team_animations(draw_input, animations, game=Game.GENSHIN)
        return await run_draw(draw_input, card.draw_animated, framed)
    return await run_draw(draw_input, card.draw)


async def draw_shiyu_card(
    draw_input: DrawInput,
    shiyu: genshin.models.ShiyuDefense,
    agent_ranks: dict[int, int],
    uid: int | None,
) -> File:
    # Backward compatibility, old ShiyuDefenseBangboo models don't have icon attribute
    bangboos = [
        bangboo
        for floor in shiyu.floors
        for bangboo in (floor.node_1.bangboo, floor.node_2.bangboo)
        if bangboo is not None
    ]
    if any(not hasattr(bangboo, "icon") for bangboo in bangboos):
        async with hb_data.ZZZClient() as client:
            bangboo_icons = {bangboo.id: bangboo.icon for bangboo in client.get_bangboos()}

        for bangboo in bangboos:
            if not hasattr(bangboo, "icon") and bangboo.id in bangboo_icons:
                setattr(bangboo, "icon", bangboo_icons[bangboo.id])  # ruff:ignore[set-attr-with-constant]

    # Backward compatibility, some old ShiyuDefenseCharacter models don't have icon attribute
    for floor in shiyu.floors:
        for character in floor.node_1.characters + floor.node_2.characters:
            if not hasattr(character, "icon"):
                icon = str(
                    ZZZ_V2_GAME_RECORD / f"role_square_avatar/role_square_avatar_{character.id}.png"
                )
                setattr(character, "icon", icon)  # ruff:ignore[set-attr-with-constant]

    urls = [
        character.icon
        for floor in shiyu.floors
        for character in floor.node_1.characters + floor.node_2.characters
    ]
    urls.extend(bangboo.icon for bangboo in bangboos)
    await download_images(urls, draw_input.session)

    card = funcs.zzz.ShiyuDefenseCard(shiyu, agent_ranks, uid, locale=draw_input.locale)
    buffer = await run_draw(draw_input, card.draw)

    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_block_list_card(
    draw_input: DrawInput, block_lists: Sequence[Sequence[SingleBlock | DoubleBlock]]
) -> File:
    if not block_lists:
        msg = "No block lists to draw."
        raise ValueError(msg)

    urls: list[str] = []
    for block_list in block_lists:
        for block in block_list:
            if isinstance(block, SingleBlock):
                urls.append(block.icon)
            else:
                urls.extend((block.icon1, block.icon2))

    await download_images(urls, draw_input.session)

    card = funcs.block_list.BlockListCard(block_lists, dark_mode=draw_input.dark_mode)
    buffer = await run_draw(draw_input, card.draw)
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_assault_card(
    draw_input: DrawInput, data: genshin.models.DeadlyAssault, uid: int | None = None
) -> File:
    urls: list[str] = []
    for challenge in (*data.challenges, *data.hard_challenges):
        urls.extend((challenge.boss.icon, challenge.boss.badge_icon))
        urls.extend(buff.icon for buff in challenge.buffs)
        urls.extend(agent.icon for agent in challenge.agents)
        if challenge.bangboo is not None and hasattr(challenge.bangboo, "icon"):
            urls.append(challenge.bangboo.icon)
    await download_images(urls, draw_input.session)

    card = funcs.zzz.AssaultCard(data, draw_input.locale, uid)
    buffer = await run_draw(draw_input, card.draw)
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_labyrinth_card(
    draw_input: DrawInput, data: genshin.models.LabyrinthSummary, uid: int | None = None
) -> File:
    urls = [badge.icon for badge in data.badges.list if badge.unlocked]
    urls.extend(item.icon for item in data.collectibles.list if item.unlocked)
    await download_images(urls, draw_input.session)

    card = funcs.zzz.LabyrinthCard(data, draw_input.locale, uid)
    buffer = await run_draw(draw_input, card.draw)
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_labyrinth_collection_card(
    draw_input: DrawInput, data: genshin.models.LabyrinthSummary, page: int, uid: int | None = None
) -> File:
    await download_images([item.icon for item in data.collectibles.list], draw_input.session)

    card = funcs.zzz.LabyrinthCollectionCard(data, draw_input.locale, uid, page=page)
    buffer = await run_draw(draw_input, card.draw)
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_annihilation_card(
    draw_input: DrawInput, data: genshin.models.AnnihilationSimulacrum, uid: int | None = None
) -> File:
    urls: list[str] = []
    for challenge in data.challenges:
        urls.extend((challenge.boss.icon, challenge.boss.medal.icon))
        urls.extend(agent.icon for agent in challenge.agents)
    await download_images(urls, draw_input.session)

    card = funcs.zzz.AnnihilationCard(data, draw_input.locale, uid)
    buffer = await run_draw(draw_input, card.draw)
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_hard_challenge(
    draw_input: DrawInput,
    data: genshin.models.HardChallenge,
    uid: str,
    *,
    mode: HardChallengeMode,
    stygian_detail: hakushin.gi.StygianDetail,
) -> File:
    urls: list[str] = []
    challenges = data.single_player.challenges if mode == "single" else data.multi_player.challenges
    for challenge in challenges:
        urls.append(challenge.enemy.icon)
        urls.extend(char.icon for char in challenge.team)

    for level in stygian_detail.levels.values():
        for e in level.enemies.values():
            if e.recommendation is None:
                continue

            for rec in {e.recommendation.recommend, e.recommendation.dont_recommend}:
                if rec is None:
                    continue

                presets = hakushin.utils.extract_sprite_presets(rec)
                urls.extend(p[1] for p in presets)

    await download_images(urls, draw_input.session)

    card = funcs.genshin.HardChallengeCard(
        data,
        uid,
        draw_input.locale,
        mode=mode,
        stygian_detail=stygian_detail,
        dark_mode=draw_input.dark_mode,
    )
    buffer = await run_draw(draw_input, card.draw)
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_anomaly_card(
    draw_input: DrawInput, data: genshin.models.AnomalyRecord, uid: int | None
) -> File:
    urls = [data.boss.icon]
    if data.boss_record and data.boss_record.has_data:
        urls.append(data.boss_record.buff.icon)
        urls.extend(HSR_DEFAULT_ART_URL.format(char_id=c.id) for c in data.boss_record.characters)

    for r in data.mini_boss_records:
        urls.extend(c.icon for c in r.characters)

    await download_images(urls, draw_input.session)

    card = funcs.hsr.AnomalyArbitrationCard(data, draw_input.locale, uid)
    buffer = await run_draw(draw_input, card.draw)
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_shiyu_v2_card(
    draw_input: DrawInput, shiyu: genshin.models.ShiyuDefenseV2, uid: int | None
) -> File:
    urls: list[str] = []
    if shiyu.fourth_frontier is not None:
        for layer in shiyu.fourth_frontier.layers:
            urls.extend([char.icon for char in layer.characters])
            if layer.bangboo is not None:
                urls.append(layer.bangboo.icon)

    if shiyu.fifth_frontier is not None:
        for layer in shiyu.fifth_frontier.layers:
            urls.append(layer.boss_icon)
            urls.extend([char.icon for char in layer.characters])
            if layer.bangboo is not None:
                urls.append(layer.bangboo.icon)

    await download_images(urls, draw_input.session)

    card = funcs.zzz.ShiyuV2Card(shiyu, uid=uid, locale=draw_input.locale)
    buffer = await run_draw(draw_input, card.draw)

    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)


async def draw_gacha_summary_card(draw_input: DrawInput, summary: GachaSummary) -> File:
    if summary.game is Game.GENSHIN:
        await funcs.genshin.resolve_gi_gacha_summary_art(summary, draw_input.session)
        card = funcs.genshin.GIGachaSummaryCard(summary, locale=draw_input.locale)
    elif summary.game is Game.STARRAIL:
        await funcs.hsr.resolve_hsr_gacha_summary_art(summary, draw_input.session)
        card = funcs.hsr.HSRGachaSummaryCard(summary, locale=draw_input.locale)
    elif summary.game is Game.ZZZ:
        await funcs.zzz.resolve_zzz_gacha_summary_art(summary, draw_input.session)
        card = funcs.zzz.ZZZGachaSummaryCard(summary, locale=draw_input.locale)
    else:
        msg = f"Unsupported game for gacha summary card: {summary.game}"
        raise ValueError(msg)

    items = [summary.latest, *summary.previous] if summary.latest is not None else []
    urls = [summary.avatar_url]
    for item in items:
        urls.extend((item.art_url, item.icon_url))
    await download_images(urls, draw_input.session)

    buffer = await run_draw(draw_input, card.draw)
    buffer.seek(0)
    return File(buffer, filename=draw_input.filename)
