"""Инструмент `get_task_case`: дело задачи подряд страницами (TRK-848, решение TRK~48#5).

Шапка — задача (ключ и название), число записей дела и краткая сводка: части последней
сводки в тех пределах, что у `state.last_summary` (`REASON_LIMIT`, `UNMEASURED_LIMIT`).
Дальше записи подряд, по умолчанию от старых к новым. Страницу, порядок, обрезку тела и
курсор держит общая часть `app/mcp/tools/case/case_pages.py` и окно чтения
`app/services/case_window.py`: их же берут инструменты дела обсуждения, проекта и области.
"""

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from app.db.models.entry import Entry
from app.domain.state import REASON_LIMIT, UNMEASURED_LIMIT, clip
from app.mcp.arguments import TaskKeyArg
from app.mcp.tools.case.arguments import (
    BodiesLimitArg,
    EntryQueryArg,
    OrderArg,
    PageArg,
    WindowCursorArg,
)
from app.mcp.tools.case.case_pages import CaseEntryView, fit_case, header_reserve
from app.mcp.tools.case.views import entry
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import PositionView
from app.services import case as case_service
from app.services import case_window
from app.services import files as files_service
from app.services import tasks as tasks_service

#: Заголовок сводки в шапке: как заголовок записи в `state.recent`.
SUMMARY_TITLE_LIMIT = REASON_LIMIT


class CaseTaskView(BaseModel):
    """The task whose case this is."""

    key: str
    title: str


class CaseSummaryView(BaseModel):
    """Latest summary of the case in brief: what stands in the way and the next step."""

    no: int
    at: str
    title: str
    next_step: str
    blockers: str
    unmeasured: str | None = None


class TaskCaseView(PositionView):
    """One page of a task's case: the header, then the entries one after another."""

    task: CaseTaskView
    summary: CaseSummaryView | None = Field(
        description=(
            "The latest summary in brief; `null` while the case has none, and on a page that "
            "already shows it whole among `items`"
        )
    )
    items: list[CaseEntryView]


def register(tools: Toolset) -> None:
    """Объявляет `get_task_case`."""
    runtime = tools.runtime

    @tools.tool(title="Get task case", annotations=READ_ONLY)
    async def get_task_case(
        key: TaskKeyArg,
        query: EntryQueryArg = None,
        order: OrderArg = "asc",
        page: PageArg = "first",
        limit: BodiesLimitArg = None,
        cursor: WindowCursorArg = None,
    ) -> TaskCaseView:
        """Reads the case of one task as a run of entries — number, type, author, time,
        title, body, payload, references — under a short header: the task, the numbers
        and cursors of the window and the latest summary cut to its next step and
        blockers.

        A page is filled by characters, not by count: a short page is not the end, only
        `next_cursor: null` is. A cut body names its full length in `body_length`; its rest is
        `read_entries(key, nos=[no], body_from=<characters already read>)`.
        """
        async with runtime.call() as (session, actor):
            task = await tasks_service.get_task(session, key)
            request = case_window.window(
                kind="get_task_case",
                owner=task.key,
                order=order,
                start=page,
                cursor=cursor,
                size=await tools.page_limit(session, limit),
                query=query,
            )
            found = await case_window.task_window(
                session, task, actor=actor, request=request, query=query
            )
            summary = await case_service.last_summary(session, task, actor=actor)
            header = TaskCaseView(
                task=CaseTaskView(key=task.key, title=task.title),
                total=0,
                shown=0,
                before=0,
                after=0,
                summary=None if summary is None else _summary(summary),
                items=[],
                next_cursor=None,
                prev_cursor=None,
            )
            attached = await files_service.entry_attachments(session, found.items)
            titles = await case_service.entry_ref_titles(
                session,
                found.items,
                actor=actor,
                lifts=[ref for refs in found.lifts.values() for ref in refs],
            )
            shown = fit_case(
                found.items,
                lambda item: entry(
                    item,
                    task_key=task.key,
                    lifted_by=found.lifts.get(item.no),
                    titles=titles,
                    files=attached.get(item.id),
                ),
                reserve=header_reserve(header),
                trim_head=request.trim_head,
            )
            place = await case_window.position(
                session, found.conditions, request, [item.no for item in shown]
            )
            if summary is not None and any(item.no == summary.no for item in shown):
                # Одна запись на ответ один раз: сводка на странице уже стоит в `items`.
                header = header.model_copy(update={"summary": None})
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


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ")


def _summary(value: Entry) -> CaseSummaryView:
    """Краткая сводка из записи: части в пределах `state.last_summary`."""
    payload = value.payload
    unmeasured = payload.get("unmeasured")
    return CaseSummaryView(
        no=value.no,
        at=_stamp(value.created_at),
        title=clip(value.title, SUMMARY_TITLE_LIMIT),
        next_step=clip(str(payload.get("next_step", "")), REASON_LIMIT),
        blockers=clip(str(payload.get("blockers", "")), REASON_LIMIT),
        unmeasured=None if unmeasured is None else clip(str(unmeasured), UNMEASURED_LIMIT),
    )
