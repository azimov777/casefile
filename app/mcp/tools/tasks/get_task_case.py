"""Инструмент `get_task_case`: дело задачи подряд страницами (TRK-848, решение TRK~48#5).

Шапка — задача (ключ и название), число записей дела и краткая сводка: части последней
сводки в тех пределах, что у `state.last_summary` (`REASON_LIMIT`, `UNMEASURED_LIMIT`).
Дальше записи подряд, по умолчанию от старых к новым. Страницу, порядок, обрезку тела и
курсор держит общая часть `app/mcp/tools/case/case_pages.py`: её же берут инструменты дела
обсуждения, проекта и области.
"""

from datetime import UTC, datetime

from pydantic import BaseModel, Field

from app.db.models.entry import Entry
from app.db.pagination import resolve_limit
from app.domain.state import REASON_LIMIT, UNMEASURED_LIMIT, clip
from app.mcp.arguments import CursorArg, LimitArg, TaskKeyArg
from app.mcp.tools.case.case_pages import (
    CaseEntryView,
    LastArg,
    SinceArg,
    case_page,
    header_reserve,
)
from app.mcp.tools.case.views import entry
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import case as case_service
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


class TaskCaseView(BaseModel):
    """One page of a task's case: the header, then the entries one after another."""

    task: CaseTaskView
    total: int = Field(description="How many entries the whole case holds, of every type")
    summary: CaseSummaryView | None = Field(
        description="The latest summary in brief; `null` while the case has none"
    )
    items: list[CaseEntryView]
    next_cursor: str | None = Field(
        description=(
            "Cursor of the next page, sent back as `cursor`; `null` means this page is the last one"
        )
    )


def register(tools: Toolset) -> None:
    """Объявляет `get_task_case`."""
    runtime = tools.runtime

    @tools.tool(title="Get task case", annotations=READ_ONLY)
    async def get_task_case(
        key: TaskKeyArg,
        last: LastArg = None,
        since: SinceArg = None,
        limit: LimitArg = None,
        cursor: CursorArg = None,
    ) -> TaskCaseView:
        """Reads the case of one task as a run of entries — number, type, author, time,
        title, body, payload, references — under a short header: the task, the number of
        entries and the latest summary cut to its next step and blockers.

        Entries come one after another from the oldest to the newest, and `next_cursor`
        leads to newer ones; `last` turns it round, with the latest entries first and
        `next_cursor` leading to older ones, and `since` keeps the entries from a date on.
        Pages are filled by characters, not by count: a short page is not the end, only
        `next_cursor: null` is. A cut body names its full length in `body_length`, and
        `read_entries` gives the rest.
        """
        async with runtime.call() as (session, actor):
            task = await tasks_service.get_task(session, key)
            if since is not None and since.tzinfo is None:
                since = since.replace(tzinfo=UTC)
            newest = last is not None or case_service.cursor_is_newest(cursor)
            size = (
                resolve_limit(last) if last is not None else await tools.page_limit(session, limit)
            )
            listed = await case_service.list_entries(
                session,
                task,
                actor=actor,
                since=since,
                newest=newest,
                limit=size,
                cursor=cursor,
            )
            summary = await case_service.last_summary(session, task, actor=actor)
            header = TaskCaseView(
                task=CaseTaskView(key=task.key, title=task.title),
                total=await case_service.count_entries(session, task),
                summary=None if summary is None else _summary(summary),
                items=[],
                next_cursor=None,
            )
            attached = await files_service.entry_attachments(session, listed.items)
            titles = await case_service.entry_ref_titles(
                session,
                listed.items,
                actor=actor,
                lifts=[ref for refs in listed.lifts.values() for ref in refs],
            )
            shown = case_page(
                listed.items,
                lambda item: entry(
                    item,
                    task_key=task.key,
                    lifted_by=listed.lifts.get(item.no),
                    titles=titles,
                    files=attached.get(item.id),
                ),
                service_cursor=listed.next_cursor,
                reserve=header_reserve(header),
                newest=newest,
            )
            return header.model_copy(
                update={"items": shown.items, "next_cursor": shown.next_cursor}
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
