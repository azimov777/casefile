"""Инструмент `list_task_entries`: опись дела задачи страницами, без тел."""

from typing import Annotated

from pydantic import Field

from app.domain.case import HEADING_PAGE_LIMIT
from app.mcp.arguments import CursorArg, LimitArg, TaskKeyArg
from app.mcp.tools.case.arguments import AfterNoArg, EntryTypesArg
from app.mcp.tools.case.views import EntryRowView, entry_row
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import CountedPageView
from app.services import case as case_service
from app.services import tasks as tasks_service

OpenArg = Annotated[
    bool,
    Field(
        description=("`true`: only remarks without a resolution and questions without an answer")
    ),
]


def register(tools: Toolset) -> None:
    """Объявляет `list_task_entries`."""
    runtime = tools.runtime

    @tools.tool(title="List case entries", annotations=READ_ONLY)
    async def list_task_entries(
        key: TaskKeyArg,
        types: EntryTypesArg = None,
        after_no: AfterNoArg = None,
        open: OpenArg = False,
        limit: LimitArg = None,
        cursor: CursorArg = None,
    ) -> CountedPageView[EntryRowView]:
        """Lists the entries of one task's case by pages, without bodies, in number order.

        A row is `no`, `type`, `author`, `created_at`, `title` and `target`, what the entry
        refers to by its type: a verdict its check, a resolution its remark, an answer its
        question, a link the other task with its title, an attach or detach the discussion
        with its title.

        `limit` is at most 44 here; a larger one is refused with `invalid_page_size`.

        Filters combine with `and`. `total` is the number of all entries the filters match
        at the moment of reading, `next_cursor: null` means the last page of that moment;
        entries filed later come after it. Entry bodies come from `read_entries`.
        """
        async with runtime.call() as (session, actor):
            task = await tasks_service.get_task(session, key)
            size = await tools.page_limit(session, limit)
            if not limit:
                size = min(size, HEADING_PAGE_LIMIT)
            listed = await case_service.list_headings(
                session,
                task,
                actor=actor,
                types=types,
                after_no=after_no,
                only_open=open,
                limit=size,
                cursor=cursor,
            )
            return CountedPageView(
                items=[entry_row(row.heading, row.target) for row in listed.items],
                next_cursor=listed.next_cursor,
                total=listed.total or 0,
            )
