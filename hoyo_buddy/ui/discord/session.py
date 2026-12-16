from __future__ import annotations

import asyncio
import base64
import contextlib
import secrets
import zlib
from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

import discord
import orjson
import pydantic

from hoyo_buddy.bot.error_handler import get_error_embed
from hoyo_buddy.db import get_locale
from hoyo_buddy.embeds import ErrorEmbed
from hoyo_buddy.l10n import LocaleStr

from .button import Button, ToggleUIButton
from .select import (
    NEXT_PAGE_VALUE,
    PREV_PAGE_VALUE,
    PaginatorSelect,
    Select,
    next_page_option,
    prev_page_option,
)
from .view import LayoutView, View, ViewMixin

if TYPE_CHECKING:
    import datetime
    import re
    from collections.abc import Callable

    from hoyo_buddy.enums import Locale
    from hoyo_buddy.types import Interaction, User

    from .select import SelectOption
    from .view import LayoutViewItem

__all__ = (
    "ClassicSessionView",
    "SessionButton",
    "SessionSelect",
    "SessionState",
    "SessionView",
    "reply_if_unanswered",
)

# Buttons and selects need different prefixes: discord.py keys dynamic items by their compiled
# pattern, so a shared template would make one class overwrite the other.
BUTTON_PREFIX = "sb:"
SELECT_PREFIX = "ss:"
_ID_PATTERN = r"(?P<sid>[\w-]{12}):(?P<action>.+)"

# Discord fails an interaction that gets no response within 3 seconds.
UNANSWERED_GRACE_SECONDS = 2.5

_SESSION_VIEWS: dict[str, type[_SessionMixin[Any]]] = {}


class PaginatorSelectState(pydantic.BaseModel):
    page: int
    options: list[tuple[str, bool]]
    """Shown options as (value, default) pairs."""
    max_values: int


class SessionState(pydantic.BaseModel):
    author_id: int
    ui_hidden: bool = False
    paginator_selects: dict[str, PaginatorSelectState] = pydantic.Field(default_factory=dict)
    """Page and options shown by each paginated select, which other state can't rebuild."""


class _SessionMixin[S: SessionState](ViewMixin):
    """The session logic of SessionView and ClassicSessionView, see SessionView."""

    kind: ClassVar[str]
    state_model: ClassVar[type[SessionState]]
    session_ttl: ClassVar[int] = 60 * 60
    """Seconds the view keeps working after it was last saved."""
    stores_data: ClassVar[bool] = False
    """Whether the view saves a data blob with `save_data`, kept alive along with the state."""

    state: S
    sid: str
    stop: Callable[[], None]

    def _init_session(self, state: S, sid: str | None) -> None:
        self.state = state
        self.sid = sid or secrets.token_urlsafe(9)
        # discord.py never stores a stopped view, so clicks only reach it through the session
        # routing, in whichever process receives them. This also drops the in-memory timeout;
        # expiry is the cache TTL.
        self.stop()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "kind" in cls.__dict__:
            _SESSION_VIEWS[cls.kind] = cls

    @classmethod
    async def restore(cls, sid: str, state: S, i: Interaction) -> Self | None:
        """Rebuild the view for an interaction. Return None if it can no longer be shown."""
        raise NotImplementedError

    async def handle(self, action: str, i: Interaction, values: list[str]) -> None:  # ruff:ignore[unused-method-argument]
        """Run the callback of the item whose custom ID is `action`."""
        item = self._find_item(action)
        if item is None:
            # Clicked in an older message of the session, showing items the view has since left
            await _send_expired(i)
            return
        if isinstance(item, discord.ui.Select):
            item._refresh_state(i, cast("Any", i.data))
        try:
            await item.callback(i)
        except Exception as e:
            await self.on_error(i, e, item)

    def _scope_custom_ids(self, item: discord.ui.Item[Any]) -> None:
        for child in (item, *getattr(item, "walk_children", tuple)()):
            self._scope_custom_id(child)

    def _scope_custom_id(self, item: discord.ui.Item[Any]) -> None:
        if not isinstance(item, discord.ui.Button | discord.ui.Select):
            return
        if isinstance(item, discord.ui.Button) and item.url:
            return

        custom_id = cast("str", item.custom_id)
        if custom_id.startswith((BUTTON_PREFIX, SELECT_PREFIX)):
            return
        if not item._provided_custom_id:
            msg = f"{item!r} in session view {self!r} needs an explicit custom_id"
            raise ValueError(msg)

        prefix = BUTTON_PREFIX if isinstance(item, discord.ui.Button) else SELECT_PREFIX
        item.custom_id = f"{prefix}{self.sid}:{custom_id}"

    def get_item(self, custom_id: str) -> Any:
        for prefix in (BUTTON_PREFIX, SELECT_PREFIX, ""):
            scoped_id = f"{prefix}{self.sid}:{custom_id}" if prefix else custom_id
            with contextlib.suppress(ValueError):
                return ViewMixin.get_item(self, scoped_id)

        msg = f"No item found with custom_id {custom_id!r}"
        raise ValueError(msg)

    def _find_item(self, custom_id: str) -> Any:
        with contextlib.suppress(ValueError):
            return self.get_item(custom_id)
        return None

    def _save_shared_state(self) -> None:
        toggle_ui_btn = self._find_item("toggle_ui")
        self.state.ui_hidden = (
            isinstance(toggle_ui_btn, ToggleUIButton) and toggle_ui_btn._mode == "show"
        )
        # The selects aren't in the view while the UI is hidden
        if self.state.ui_hidden:
            return

        self.state.paginator_selects = {
            cast("str", item.custom_id).removeprefix(f"{SELECT_PREFIX}{self.sid}:"): (
                PaginatorSelectState(
                    page=item.page_index,
                    options=[(option.value, option.default) for option in item.options],
                    max_values=item.max_values,
                )
            )
            for item in self.walk_children()
            if isinstance(item, PaginatorSelect)
        }

    def _restore_shared_state(self) -> None:
        for custom_id, saved in self.state.paginator_selects.items():
            select = self._find_item(custom_id)
            if not isinstance(select, PaginatorSelect):
                continue

            options = {option.value: option for option in select.options_before_split}
            options |= {NEXT_PAGE_VALUE: next_page_option(), PREV_PAGE_VALUE: prev_page_option()}
            if any(value not in options for value, _ in saved.options):
                continue

            for value, default in saved.options:
                options[value].default = default
            select.page_index = saved.page
            select.options = [options[value] for value, _ in saved.options]
            select.max_values = saved.max_values
            select.translate(self.locale)

        # Classic views keep the hidden items in memory only, so they always restore shown
        if self.state.ui_hidden and isinstance(self, LayoutView):
            toggle_ui_btn = self._find_item("toggle_ui")
            if isinstance(toggle_ui_btn, ToggleUIButton):
                toggle_ui_btn._toggle_layout(self)

    async def save(self, i: Interaction) -> None:
        self._save_shared_state()
        await i.client.cache.set(
            _cache_key(self.sid),
            {"kind": self.kind, "state": self.state.model_dump(mode="json")},
            ttl=self.session_ttl,
        )
        if self.stores_data:
            await i.client.cache.expire(_data_key(self.sid), self.session_ttl)

    async def save_data(self, i: Interaction, data: dict[str, Any]) -> None:
        """Save data that doesn't change with interactions, such as API responses."""
        await i.client.cache.set(
            _data_key(self.sid), data, ttl=self.session_ttl, dumps_fn=_compress
        )

    @staticmethod
    async def load_data(i: Interaction, sid: str) -> dict[str, Any] | None:
        return await i.client.cache.get(_data_key(sid), loads_fn=_decompress)


class SessionView[S: SessionState](_SessionMixin[S], LayoutView):
    """A view whose state lives in the bot cache, so any process can handle its interactions.

    Subclasses set `kind` (unique, stored in the cache) and `state_model`, and implement
    `restore`. Clicks run the callback of the item with the clicked custom ID, unless `handle`
    is overridden. Every button and select needs an explicit custom ID, which gets scoped to the
    session when added. Call `save` before sending the view.

    Paginated selects and the hide UI toggle are saved and restored here, so `restore` only
    needs to rebuild the rest.
    """

    def __init__(self, state: S, *, sid: str | None, author: User, locale: Locale) -> None:
        super().__init__(author=author, locale=locale)
        self._init_session(state, sid)

    def add_item(self, item: LayoutViewItem, *, translate: bool = True) -> Self:
        super().add_item(item, translate=translate)
        self._scope_custom_ids(item)
        return self


class ClassicSessionView[S: SessionState](_SessionMixin[S], View):
    """SessionView for views sent with embeds and rows of components, instead of Components V2.

    The message's embeds aren't part of the view, so callbacks that need them should read
    `i.message.embeds` rather than keep them on the view.
    """

    def __init__(self, state: S, *, sid: str | None, author: User, locale: Locale) -> None:
        super().__init__(author=author, locale=locale)
        self._init_session(state, sid)

    def add_item(self, item: Button[Any] | Select[Any], *, translate: bool = True) -> Self:
        super().add_item(item, translate=translate)
        self._scope_custom_ids(item)
        return self


class SessionButton(discord.ui.DynamicItem[Button[Any]], template=BUTTON_PREFIX + _ID_PATTERN):
    def __init__(
        self,
        sid: str,
        action: str,
        *,
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        label: LocaleStr | str | None = None,
        emoji: str | None = None,
        disabled: bool = False,
    ) -> None:
        super().__init__(
            Button(
                custom_id=f"{BUTTON_PREFIX}{sid}:{action}",
                style=style,
                label=label,
                emoji=emoji,
                disabled=disabled,
            )
        )
        self.sid = sid
        self.action = action

    @classmethod
    async def from_custom_id(
        cls, _interaction: Interaction, _item: discord.ui.Item[Any], match: re.Match[str], /
    ) -> Self:
        return cls(match["sid"], match["action"])

    def translate(self, locale: Locale) -> None:
        self.item.translate(locale)

    @property
    def disabled(self) -> bool:
        return self.item.disabled

    @disabled.setter
    def disabled(self, value: bool) -> None:
        self.item.disabled = value

    async def callback(self, interaction: Interaction) -> None:
        await _run_action(interaction, self.sid, self.action, [])


class SessionSelect(discord.ui.DynamicItem[Select[Any]], template=SELECT_PREFIX + _ID_PATTERN):
    def __init__(
        self,
        sid: str,
        action: str,
        *,
        options: list[SelectOption] | None = None,
        placeholder: LocaleStr | str | None = None,
        min_values: int = 1,
        max_values: int = 1,
        disabled: bool = False,
    ) -> None:
        super().__init__(
            Select(
                custom_id=f"{SELECT_PREFIX}{sid}:{action}",
                options=options or [],
                placeholder=placeholder,
                min_values=min_values,
                max_values=max_values,
                disabled=disabled,
            )
        )
        self.sid = sid
        self.action = action

    @classmethod
    async def from_custom_id(
        cls, _interaction: Interaction, _item: discord.ui.Item[Any], match: re.Match[str], /
    ) -> Self:
        return cls(match["sid"], match["action"])

    def translate(self, locale: Locale) -> None:
        self.item.translate(locale)

    @property
    def disabled(self) -> bool:
        return self.item.disabled

    @disabled.setter
    def disabled(self, value: bool) -> None:
        self.item.disabled = value

    async def callback(self, interaction: Interaction) -> None:
        values = cast("dict[str, Any]", interaction.data).get("values", [])
        await _run_action(interaction, self.sid, self.action, values)


def _cache_key(sid: str) -> str:
    return f"view_session:{sid}"


def _data_key(sid: str) -> str:
    return f"view_session_data:{sid}"


# bot.cache decodes Redis values as UTF-8, so the compressed bytes are base64-encoded.
def _compress(value: dict[str, Any]) -> str:
    return base64.b64encode(zlib.compress(orjson.dumps(value))).decode()


def _decompress(value: str | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return orjson.loads(zlib.decompress(base64.b64decode(value)))


async def _send_error_embed(i: Interaction, *, title: str, description: str) -> None:
    embed = ErrorEmbed(
        await get_locale(i), title=LocaleStr(key=title), description=LocaleStr(key=description)
    )
    await LayoutView.absolute_send(i, embed=embed, ephemeral=True)


async def _send_expired(i: Interaction) -> None:
    await _send_error_embed(i, title="view_expired_title", description="view_expired_description")


async def _load_session(
    i: Interaction, sid: str
) -> tuple[type[_SessionMixin[Any]], SessionState] | None:
    data: dict[str, Any] | None = await i.client.cache.get(_cache_key(sid))
    if data is None:
        return None
    view_cls = _SESSION_VIEWS.get(data["kind"])
    if view_cls is None:
        return None

    try:
        state = view_cls.state_model.model_validate(data["state"])
    except pydantic.ValidationError:
        # Saved by a version of the bot whose state model has since changed
        return None
    return view_cls, state


async def _restore_view(
    view_cls: type[_SessionMixin[Any]], sid: str, state: SessionState, i: Interaction
) -> _SessionMixin[Any] | None:
    view = await view_cls.restore(sid, state, i)
    if view is not None:
        view._restore_shared_state()
    return view


async def _run_action(i: Interaction, sid: str, action: str, values: list[str]) -> None:
    try:
        session = await _load_session(i, sid)
        if session is None:
            await _send_expired(i)
            return

        view_cls, state = session
        if i.user.id != state.author_id:
            await _send_error_embed(
                i, title="interaction_failed_title", description="interaction_failed_description"
            )
            return

        view = await _restore_view(view_cls, sid, state, i)
        if view is None:
            await _send_expired(i)
            return

        await view.handle(action, i, values)
        await view.save(i)
    except Exception as e:
        embed, recognized = get_error_embed(e, await get_locale(i))
        if not recognized:
            i.client.capture_exception(e)
        await LayoutView.absolute_send(i, embed=embed, ephemeral=True)


async def reply_if_unanswered(i: Interaction, process_started_at: datetime.datetime) -> None:
    """Tell the user a menu expired when nothing in this process will answer its interaction.

    Covers in-memory views sent by a previous process, which no longer exist after a restart.
    """
    if i.type is not discord.InteractionType.component or i.message is None:
        return
    custom_id: str = cast("dict[str, Any]", i.data).get("custom_id", "")
    if custom_id.startswith((BUTTON_PREFIX, SELECT_PREFIX)):
        return
    # Messages sent by this process still have their views in memory
    if i.message.created_at >= process_started_at:
        return

    await asyncio.sleep(UNANSWERED_GRACE_SECONDS)
    if i.response.is_done():
        return
    with contextlib.suppress(discord.HTTPException, discord.InteractionResponded):
        await _send_expired(i)
