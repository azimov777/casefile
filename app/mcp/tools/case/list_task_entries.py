"""Инструмент `list_task_entries`: опись дела задачи страницами, без тел."""

from typing import Annotated

from pydantic import Field

from app.domain.case import HEADING_PAGE_LIMIT
from app.mcp.arguments import TaskKeyArg
from app.mcp.tools.case.arguments import (
    AfterNoArg,
    EntryQueryArg,
    EntryTypesArg,
    HeadingsLimitArg,
    OrderArg,
    PageArg,
    WindowCursorArg,
)
from app.mcp.tools.case.views import EntryRowView, entry_row
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import WindowView, position_fields
from app.services import case_window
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
        query: EntryQueryArg = None,
        order: OrderArg = "asc",
        page: PageArg = "first",
        limit: HeadingsLimitArg = None,
        cursor: WindowCursorArg = None,
    ) -> WindowView[EntryRowView]:
        """Lists the entries of one task's case by pages, without bodies, in number order.

        A row is `no`, `type`, `author`, `created_at`, `title` and `target`, what the entry
        refers to by its type: a verdict its check, a resolution its remark, an answer its
        question, a link the other task with its title, an attach or detach the discussion
        with its title.

        A page holds up to 44 rows: `limit` above 44 gets `invalid_page_size`.

        Filters combine with `and`. `total` is the number of all entries the filters match
        at the moment of reading, `next_cursor: null` means the last page of that moment;
        entries filed later come after it. Entry bodies come from `read_entries`.
        """
        async with runtime.call() as (session, actor):
            task = await tasks_service.get_task(session, key)
            size = await tools.page_limit(session, limit)
            if not limit:
                size = min(size, HEADING_PAGE_LIMIT)
            request = case_window.window(
                kind="list_task_entries",
                owner=task.key,
                order=order,
                start=page,
                cursor=cursor,
                size=size,
                max_size=HEADING_PAGE_LIMIT,
                query=query,
                types=types,
                after_no=after_no,
                only_open=open,
            )
            found = await case_window.heading_window(
                session,
                task,
                actor=actor,
                request=request,
                query=query,
                types=types,
                after_no=after_no,
                only_open=open,
            )
            place = await case_window.position(
                session, found.conditions, request, [row.heading.no for row in found.items]
            )
            return WindowView[EntryRowView](
                items=[entry_row(row.heading, row.target) for row in found.items],
                **position_fields(place),
            )
