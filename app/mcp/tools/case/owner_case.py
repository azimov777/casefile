"""Общая часть `get_project_case`, `get_area_case` и `get_discussion_case` (TRK-876, решение
TRK~48#5): шапка, порядок чтения и набор страницы по `last`, `since` и `cursor`.

Страницу, вид записи и курсор держит `case_pages.py`, как у `get_task_case`. Здесь то, чего
у трёх дел одинаково и нет у дела задачи: владелец без задачи и числа записей и порядок по
умолчанию. Дело задачи читают от начала, а у проекта и области сотни записей, и первая
страница «от старых» — давно заменённое: без `last`, `since` и курсора они отдают
последние записи. `since` без `last` ведёт вперёд от даты, а курсор продолжает тот порядок,
которым получен.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entry import Entry
from app.db.pagination import Page, resolve_limit
from app.domain.files import FileCard
from app.mcp.tools.case.case_pages import CaseEntryView, case_page, header_reserve
from app.mcp.tools.case.views import EntryView
from app.mcp.toolset import Toolset
from app.mcp.views import PageView
from app.services import case as case_service
from app.services import files as files_service
from app.services.auth import Actor
from app.services.decisions import Standing

__all__ = ["OwnerCaseView", "OwnerView", "owner_case"]


class OwnerView(BaseModel):
    """The project, area or discussion whose case this is."""

    address: str = Field(description="`TRK`, `TRK/mcp` or `TRK~7`")
    title: str


class OwnerCaseView(BaseModel):
    """One page of a case: the header, then the entries one after another."""

    owner: OwnerView
    total: int = Field(description="How many entries the whole case holds, of every type")
    items: list[CaseEntryView]
    next_cursor: str | None = Field(
        description=(
            "Cursor of the next page, sent back as `cursor`; `null` means this page is the last one"
        )
    )


#: Запись ответа по строке дела: статус решения, названия целей ссылок, вложения.
Build = Callable[[Entry, Standing | None, Mapping[str, str], Sequence[FileCard] | None], EntryView]

#: Страница дела от сервиса по `since`, `newest` и размеру, со статусами её решений.
Fetch = Callable[
    [datetime | None, bool, int], Awaitable[tuple[Page[Entry], Mapping[int, Standing]]]
]


async def owner_case(
    tools: Toolset,
    session: AsyncSession,
    actor: Actor,
    *,
    owner: OwnerView,
    total: int,
    build: Build,
    fetch: Fetch,
    last: int | None,
    since: datetime | None,
    limit: int | None,
    cursor: str | None,
    latest_by_default: bool,
) -> OwnerCaseView:
    """Страница дела проекта, области или обсуждения.

    `build` строит запись ответа с ключом владельца; `fetch` читает страницу сервисом.
    """
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    newest = (
        last is not None
        or case_service.cursor_is_newest(cursor)
        or (latest_by_default and since is None and cursor is None)
    )
    size = resolve_limit(last) if last is not None else await tools.page_limit(session, limit)
    listed, standing = await fetch(since, newest, size)
    header = OwnerCaseView(owner=owner, total=total, items=[], next_cursor=None)
    attached = await files_service.entry_attachments(session, listed.items)
    titles = await case_service.entry_ref_titles(session, listed.items, actor=actor)
    shown: PageView[CaseEntryView] = case_page(
        listed.items,
        lambda item: build(item, standing.get(item.no), titles, attached.get(item.id)),
        service_cursor=listed.next_cursor,
        reserve=header_reserve(header),
        newest=newest,
    )
    return header.model_copy(update={"items": shown.items, "next_cursor": shown.next_cursor})
