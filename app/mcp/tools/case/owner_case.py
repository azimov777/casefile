"""Общая часть `get_project_case`, `get_area_case` и `get_discussion_case` (TRK-876, TRK-877):
шапка и страница дела по окну чтения.

Окно — порядок, начало, курсор и `query` — то же, что у `get_task_case` и `read_*`
(`app/services/case_window.py`). Здесь то, чего у дела задачи нет: владелец без задачи и
статусы решений проекта и области.
"""

from collections.abc import Callable, Mapping, Sequence

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.discussion import Discussion
from app.db.models.entry import Entry
from app.domain.files import FileCard
from app.mcp.tools.case.case_pages import CaseEntryView, fit_case, header_reserve
from app.mcp.tools.case.views import EntryView
from app.mcp.toolset import Toolset
from app.mcp.views import PositionView
from app.services import case as case_service
from app.services import case_window
from app.services import files as files_service
from app.services.auth import Actor
from app.services.decisions import CaseOwner, Standing

__all__ = ["OwnerCaseView", "OwnerView", "owner_case"]


class OwnerView(BaseModel):
    """The project, area or discussion whose case this is."""

    address: str = Field(description="`TRK`, `TRK/mcp` or `TRK~7`")
    title: str


class OwnerCaseView(PositionView):
    """One page of a case: the header, then the entries one after another."""

    owner: OwnerView
    items: list[CaseEntryView]


#: Запись ответа по строке дела: статус решения, названия целей ссылок, вложения.
Build = Callable[[Entry, Standing | None, Mapping[str, str], Sequence[FileCard] | None], EntryView]


async def owner_case(
    tools: Toolset,
    session: AsyncSession,
    actor: Actor,
    *,
    kind: str,
    case_owner: CaseOwner | Discussion,
    owner: OwnerView,
    build: Build,
    query: str | None,
    order: str,
    page: str,
    limit: int | None,
    cursor: str | None,
) -> OwnerCaseView:
    """Страница дела проекта, области или обсуждения.

    `build` строит запись ответа с ключом владельца; `kind` — имя инструмента для отпечатка
    курсора.
    """
    request = case_window.window(
        kind=kind,
        owner=owner.address,
        order=order,
        start=page,
        cursor=cursor,
        size=await tools.page_limit(session, limit),
        query=query,
    )
    found = await case_window.owner_window(
        session, case_owner, actor=actor, request=request, query=query
    )
    header = OwnerCaseView(
        owner=owner,
        total=0,
        shown=0,
        before=0,
        after=0,
        items=[],
        next_cursor=None,
        prev_cursor=None,
    )
    attached = await files_service.entry_attachments(session, found.items)
    titles = await case_service.entry_ref_titles(session, found.items, actor=actor)
    shown = fit_case(
        found.items,
        lambda item: build(item, found.standings.get(item.no), titles, attached.get(item.id)),
        reserve=header_reserve(header),
        trim_head=request.trim_head,
    )
    place = await case_window.position(
        session, found.conditions, request, [item.no for item in shown]
    )
    return header.model_copy(
        update={
            "items": shown,
            "total": place.total,
            "shown": place.shown,
            "before": place.before,
            "after": place.after,
            "next_cursor": place.next_cursor,
            "prev_cursor": place.prev_cursor,
        }
    )
