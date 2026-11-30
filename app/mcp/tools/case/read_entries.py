"""Инструмент `read_entries`: тела записей одного дела по номерам, типам и «после»."""

from app.mcp.arguments import TaskKeyArg
from app.mcp.tools.case.arguments import (
    AfterNoArg,
    BodiesLimitArg,
    BodyFromArg,
    EntryNosArg,
    EntryQueryArg,
    EntryTypesArg,
    OrderArg,
    PageArg,
    WindowCursorArg,
)
from app.mcp.tools.case.case_pages import WINDOW_RESERVE
from app.mcp.tools.case.entry_pages import EntryPageView, fit_entries
from app.mcp.tools.case.views import entry
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import WindowView, position_fields
from app.services import case as case_service
from app.services import case_window
from app.services import files as files_service
from app.services import tasks as tasks_service


def register(tools: Toolset) -> None:
    """Объявляет `read_entries`."""
    runtime = tools.runtime

    @tools.tool(title="Read case entries", annotations=READ_ONLY)
    async def read_entries(
        key: TaskKeyArg,
        nos: EntryNosArg = None,
        types: EntryTypesArg = None,
        after_no: AfterNoArg = None,
        query: EntryQueryArg = None,
        order: OrderArg = "asc",
        page: PageArg = "first",
        body_from: BodyFromArg = 0,
        limit: BodiesLimitArg = None,
        cursor: WindowCursorArg = None,
    ) -> WindowView[EntryPageView]:
        """Returns entry bodies of one task's case, with payload, in number order.

        Filters combine with `and`: `types=["summary"]` gives every summary, `after_no`
        everything filed after the named entry, and both together the entries of those
        types filed after it. `decision` and `attempt` entries hold the choices already
        made and the attempts already tried, failed ones included.

        A draft — a decision or finding filed with `draft_for` — carries `lifted_by`: the
        entries of the named case that reference it in `refs`, empty while it is not
        lifted.

        A reference in `refs` and `lifted_by` is `ref` with the `title` of the task, entry
        or discussion it points at; a URL, a missing target and a target of a closed
        project have none. A title cut at its limit ends with `…` and `title_length`
        gives the full length; the target itself is read by its address.

        The page ends before the entry that would take the answer past its size, so it
        may hold fewer than `limit` entries: only `next_cursor: null` marks the last
        page. A long body comes cut, with `body_truncated` and `body_length`; its rest
        is read by `nos` of that one entry and `body_from`.

        Entries of many cases in one stream, with a wait for new ones, come from
        `wait_journal`.
        """
        async with runtime.call() as (session, actor):
            task = await tasks_service.get_task(session, key)
            request = case_window.window(
                kind="read_entries",
                owner=task.key,
                order=order,
                start=page,
                cursor=cursor,
                size=await tools.page_limit(session, limit),
                query=query,
                nos=nos,
                types=types,
                after_no=after_no,
            )
            found = await case_window.task_window(
                session,
                task,
                actor=actor,
                request=request,
                query=query,
                nos=nos,
                types=types,
                after_no=after_no,
            )
            attached = await files_service.entry_attachments(session, found.items)
            titles = await case_service.entry_ref_titles(
                session,
                found.items,
                actor=actor,
                lifts=[ref for refs in found.lifts.values() for ref in refs],
            )
            shown, _ = fit_entries(
                found.items,
                lambda item: entry(
                    item,
                    task_key=task.key,
                    lifted_by=found.lifts.get(item.no),
                    titles=titles,
                    files=attached.get(item.id),
                ),
                body_from=body_from,
                reserve=WINDOW_RESERVE,
                newest=request.trim_head,
            )
            place = await case_window.position(
                session, found.conditions, request, [view.no for view in shown]
            )
            return WindowView[EntryPageView](items=shown, **position_fields(place))
