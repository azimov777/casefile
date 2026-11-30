"""Окно записей дела (TRK-877): одна механика чтения для дела задачи, обсуждения, проекта
и области, на полных записях и на описи.

Окно — порядок (`order`), начало (`page`: первая страница или последняя), курсор и отбор
строкой `query`. Курсор — позиция в данных, как везде в проекте (`app/db/pagination.py`):
номер записи, сторона обхода и отпечаток запроса. Сервер между вызовами ничего не хранит,
поэтому параллельные обходы не мешают друг другу, а запись, добавленная между страницами,
не сдвигает уже пройденное: страница берётся «после номера N», а не «с места M».

Отпечаток — короткая свёртка того, что делает обход этим обходом: вид инструмента, адрес
дела, `query`, порядок и прочие аргументы отбора. `limit` в него не входит: размер страницы
можно менять между страницами. Курсор с другим отпечатком отказывает `invalid_cursor` с
причиной `cursor_mismatch`, а не продолжает чужой обход молча.

Страницу по бюджету знаков обрезает инструмент, а числа `total`, `before` и `after` и оба
курсора считаются после обрезки по тем номерам, что вошли: одним запросом на отбор
(`EntryRepository.window_position`), без обхода дела.
"""

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import ColumnElement, false
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.area import Area
from app.db.models.discussion import Discussion
from app.db.models.entry import Entry
from app.db.models.task import Task
from app.db.pagination import (
    MAX_PAGE_SIZE,
    MIN_PAGE_SIZE,
    InvalidCursorError,
    InvalidPageSizeError,
    decode_sort_cursor,
    encode_sort_cursor,
)
from app.db.repositories import EntryRepository
from app.db.repositories.entries import open_entry_condition, scope_conditions
from app.db.repositories.entry_search import compile_entry_filter, standing_condition
from app.domain.case import (
    REPLACEABLE_ENTRY_TYPES,
    EntryType,
    VerdictFacts,
    mark_outdated_verdicts,
)
from app.services import case as case_service
from app.services import closed_refs
from app.services import decisions as decisions_service
from app.services.auth import Actor
from app.services.decisions import CaseOwner
from app.services.entry_search import resolve_entry_query

__all__ = [
    "HeadingWindow",
    "OwnerWindow",
    "Position",
    "TaskWindow",
    "Window",
    "heading_window",
    "owner_window",
    "position",
    "task_window",
    "window",
]

Order = Literal["asc", "desc"]
Start = Literal["first", "last"]

#: У курсора окна нет строки-тайбрейкера: номер записи уникален в деле.
_NO_ROW = uuid.UUID(int=0)


@dataclass(frozen=True, slots=True)
class Window:
    """Как читается дело: порядок, начало, курсор, размер и отпечаток обхода."""

    order: Order
    start: Start
    cursor: str | None
    size: int
    fingerprint: str

    @property
    def ascending(self) -> bool:
        return self.order == "asc"

    def origin(self) -> tuple[int | None, bool]:
        """Откуда брать записи: номер границы и идти ли в сторону больших номеров."""
        if self.cursor is not None:
            (no, side, print_), _ = decode_sort_cursor(self.cursor, arity=3)
            if print_ != self.fingerprint:
                raise InvalidCursorError(
                    details={
                        "cursor": self.cursor,
                        "reason": "cursor_mismatch",
                        "hint": (
                            "the cursor belongs to another tool, case, `query`, `order` or "
                            "filter; start again without `cursor` or send the same arguments"
                        ),
                    }
                )
            return int(no), side > 0
        return None, self.ascending == (self.start == "first")

    @property
    def trim_head(self) -> bool:
        """Бюджет знаков набирается с хвоста показа, а не с головы: ближайшие к границе
        записи стоят в конце страницы."""
        return self.origin()[1] != self.ascending


def window(
    *,
    kind: str,
    owner: str,
    order: str | None,
    start: str | None,
    cursor: str | None,
    size: int,
    query: str | None,
    max_size: int = MAX_PAGE_SIZE,
    **filters: Any,
) -> Window:
    """Окно чтения и отпечаток обхода: `kind` — инструмент, `owner` — адрес дела.

    `max_size` — наибольший `limit` метода; сверх него отказ `invalid_page_size` с `max`.
    """
    if size < MIN_PAGE_SIZE or size > max_size:
        raise InvalidPageSizeError(details={"limit": size, "min": MIN_PAGE_SIZE, "max": max_size})
    resolved: Order = "desc" if order == "desc" else "asc"
    material = json.dumps(
        [kind, owner, (query or "").strip(), resolved, filters],
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return Window(
        order=resolved,
        start="last" if start == "last" else "first",
        cursor=cursor,
        size=size,
        fingerprint=hashlib.sha256(material.encode()).hexdigest()[:12],
    )


@dataclass(frozen=True, slots=True)
class Position:
    """Где страница в отборе: числа и курсоры в порядке показа."""

    total: int
    shown: int
    before: int
    after: int
    prev_cursor: str | None
    next_cursor: str | None


async def position(
    session: AsyncSession,
    conditions: Sequence[ColumnElement[bool]],
    request: Window,
    shown: Sequence[int],
) -> Position:
    """Числа и курсоры страницы по номерам записей, что вошли в ответ."""
    lowest = min(shown, default=None)
    highest = max(shown, default=None)
    total, below, above = await EntryRepository(session).window_position(
        conditions, lowest=lowest, highest=highest
    )
    before, after = (below, above) if request.ascending else (above, below)
    if lowest is None or highest is None:
        return Position(total, 0, 0, 0, None, None)
    if request.ascending:
        prev_edge, next_edge = (lowest, False), (highest, True)
    else:
        prev_edge, next_edge = (highest, True), (lowest, False)
    return Position(
        total=total,
        shown=len(shown),
        before=before,
        after=after,
        prev_cursor=_cursor(prev_edge, request) if before else None,
        next_cursor=_cursor(next_edge, request) if after else None,
    )


def _cursor(edge: tuple[int, bool], request: Window) -> str:
    no, forward = edge
    return encode_sort_cursor([no, 1 if forward else -1, request.fingerprint], _NO_ROW)


# --- Дело задачи ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TaskWindow:
    """Окно дела задачи: записи в порядке показа, подъёмы черновиков и условия счёта."""

    items: list[Entry]
    lifts: Mapping[int, list[str]]
    conditions: list[ColumnElement[bool]]


async def task_window(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    request: Window,
    query: str | None = None,
    nos: Sequence[int] | None = None,
    types: Sequence[EntryType] | None = None,
    after_no: int | None = None,
) -> TaskWindow:
    """Записи дела задачи с телами и подъёмами черновиков."""
    conditions = scope_conditions(Entry.task_id == task.id, nos=nos, types=types, after_no=after_no)
    conditions.extend(_query_conditions(query, supports_in_force=False))
    boundary, forward = request.origin()
    items = await EntryRepository(session).window_entries(
        conditions,
        boundary=boundary,
        forward=forward,
        size=request.size,
        ascending=request.ascending,
    )
    lifts = await case_service.draft_lifts(session, task, items)
    await closed_refs.mask_entries(session, items, actor.project_access)
    return TaskWindow(items=items, lifts=lifts, conditions=conditions)


# --- Дело проекта, области и обсуждения -------------------------------------------------


@dataclass(frozen=True, slots=True)
class OwnerWindow:
    """Окно дела проекта, области или обсуждения: записи, статусы и условия счёта."""

    items: list[Entry]
    standings: Mapping[int, decisions_service.Standing]
    conditions: list[ColumnElement[bool]]


def _owned(owner: CaseOwner | Discussion) -> ColumnElement[bool]:
    if isinstance(owner, Discussion):
        return Entry.discussion_id == owner.id
    return Entry.area_id == owner.id if isinstance(owner, Area) else Entry.project_id == owner.id


async def owner_window(
    session: AsyncSession,
    owner: CaseOwner | Discussion,
    *,
    actor: Actor,
    request: Window,
    query: str | None = None,
    nos: Sequence[int] | None = None,
    types: Sequence[EntryType] | None = None,
    attribute: str | None = None,
    text: str | None = None,
    in_force: bool | None = None,
    after_no: int | None = None,
) -> OwnerWindow:
    """Записи дела проекта, области или обсуждения с телами и статусами решений.

    У обсуждения статусов нет: прежний `in_force` ничего не находит, а `in_force` в
    `query` отвергается как неизвестное поле.
    """
    has_standing = not isinstance(owner, Discussion)
    conditions = scope_conditions(
        _owned(owner), nos=nos, types=types, attribute=attribute, text=text, after_no=after_no
    )
    entry_filter = resolve_entry_query(query, supports_in_force=has_standing)
    standings = None
    if has_standing and (in_force is not None or (entry_filter and entry_filter.uses_in_force)):
        standings = await decisions_service.case_standings(session, owner)  # type: ignore[arg-type]
    if in_force is not None:
        conditions.append(
            false() if standings is None else standing_condition(standings.not_in_force, in_force)
        )
    if entry_filter is not None:
        conditions.append(
            compile_entry_filter(
                entry_filter, not_in_force=() if standings is None else standings.not_in_force
            )
        )
    boundary, forward = request.origin()
    items = await EntryRepository(session).window_entries(
        conditions,
        boundary=boundary,
        forward=forward,
        size=request.size,
        ascending=request.ascending,
    )
    shown: dict[int, decisions_service.Standing] = {}
    replaceable = [item for item in items if item.type in REPLACEABLE_ENTRY_TYPES]
    if has_standing and replaceable:
        if standings is None:
            standings = await decisions_service.case_standings(session, owner)  # type: ignore[arg-type]
        shown = {item.no: standings.of_number(item.no) for item in replaceable}
    await closed_refs.mask_entries(session, items, actor.project_access)
    return OwnerWindow(items=items, standings=shown, conditions=conditions)


# --- Опись ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HeadingWindow:
    """Окно описи дела: строки без тел, статусы решений и условия счёта."""

    items: list[case_service.HeadingRow]
    standings: Mapping[int, decisions_service.Standing] = field(default_factory=dict)
    conditions: list[ColumnElement[bool]] = field(default_factory=list)


async def heading_window(
    session: AsyncSession,
    owner: Task | CaseOwner,
    *,
    actor: Actor,
    request: Window,
    query: str | None = None,
    types: Sequence[EntryType] | None = None,
    text: str | None = None,
    in_force: bool | None = None,
    after_no: int | None = None,
    only_open: bool = False,
) -> HeadingWindow:
    """Опись дела задачи, проекта или области страницей без тел."""
    is_task = isinstance(owner, Task)
    conditions = scope_conditions(
        Entry.task_id == owner.id if is_task else _owned(owner),  # type: ignore[arg-type]
        types=types,
        text=None if is_task else text,
        after_no=after_no,
    )
    if only_open:
        conditions.append(open_entry_condition())
    entry_filter = resolve_entry_query(query, supports_in_force=not is_task)
    standings = None
    if not is_task and (in_force is not None or (entry_filter and entry_filter.uses_in_force)):
        standings = await decisions_service.case_standings(session, owner)  # type: ignore[arg-type]
    if in_force is not None and standings is not None:
        conditions.append(standing_condition(standings.not_in_force, in_force))
    if entry_filter is not None:
        conditions.append(
            compile_entry_filter(
                entry_filter, not_in_force=() if standings is None else standings.not_in_force
            )
        )
    boundary, forward = request.origin()
    headings = await EntryRepository(session).window_headings(
        conditions,
        boundary=boundary,
        forward=forward,
        size=request.size,
        ascending=request.ascending,
    )
    if isinstance(owner, Task) and any(isinstance(row.facts, VerdictFacts) for row in headings):
        # `outdated` вердикта считается по порядку всех записей дела (TRK-890).
        marked = {
            row.no: row
            for row in mark_outdated_verdicts(await EntryRepository(session).headings(owner.id))
        }
        headings = [marked.get(row.no, row) for row in headings]
    rows = await case_service.heading_rows(session, headings, actor=actor)
    shown: dict[int, decisions_service.Standing] = {}
    replaceable = [row for row in headings if row.type in REPLACEABLE_ENTRY_TYPES]
    if not is_task and replaceable:
        if standings is None:
            standings = await decisions_service.case_standings(session, owner)  # type: ignore[arg-type]
        shown = {row.no: standings.of_number(row.no) for row in replaceable}
    return HeadingWindow(items=rows, standings=shown, conditions=conditions)


def _query_conditions(query: str | None, *, supports_in_force: bool) -> list[ColumnElement[bool]]:
    entry_filter = resolve_entry_query(query, supports_in_force=supports_in_force)
    return [] if entry_filter is None else [compile_entry_filter(entry_filter)]
