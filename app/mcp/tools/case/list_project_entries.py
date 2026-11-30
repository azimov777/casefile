"""Инструмент `list_project_entries`: опись дела проекта или области страницами, без тел."""

from app.domain.case import HEADING_PAGE_LIMIT
from app.mcp.arguments import CaseOwnerKeyArg
from app.mcp.tools.case.arguments import (
    AfterNoArg,
    EntryQueryArg,
    EntryTextArg,
    EntryTypesArg,
    HeadingsLimitArg,
    InForceArg,
    OrderArg,
    PageArg,
    WindowCursorArg,
)
from app.mcp.tools.case.views import OwnedEntryRowView, owned_entry_row
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import WindowView, position_fields
from app.services import areas as areas_service
from app.services import case as case_service
from app.services import case_window


def register(tools: Toolset) -> None:
    """Объявляет `list_project_entries`."""
    runtime = tools.runtime

    @tools.tool(title="List project entries", annotations=READ_ONLY)
    async def list_project_entries(
        key: CaseOwnerKeyArg,
        types: EntryTypesArg = None,
        in_force: InForceArg = None,
        text: EntryTextArg = None,
        after_no: AfterNoArg = None,
        query: EntryQueryArg = None,
        order: OrderArg = "asc",
        page: PageArg = "first",
        limit: HeadingsLimitArg = None,
        cursor: WindowCursorArg = None,
    ) -> WindowView[OwnedEntryRowView]:
        """Lists the titles of a project's or area's case, bodies left out, in order of `no`
        and by pages: the decisions and findings in force, the rest of the case, or both.

        A row is `ref`, `no`, `type`, `author`, `created_at` and `title`, with `target` where
        the entry names one, and on a decision or finding `status` and the number that
        superseded it in `superseded_by`. `types=["decision"]` with `in_force=true` gives the
        decisions that set the work; `in_force=false` gives those out of force.

        At most 44 rows come in a page; a larger `limit` is refused with `invalid_page_size`.
        The filters are joined by `and`, `text` looks in titles and bodies. `total` counts
        the matches as of the call, and a page without `next_cursor` ends that count. The
        bodies of the rows are read by `read_project_entries`.
        """
        async with runtime.call() as (session, actor):
            owner = await areas_service.get_owner(session, key)
            size = await tools.page_limit(session, limit)
            if not limit:
                size = min(size, HEADING_PAGE_LIMIT)
            request = case_window.window(
                kind="list_project_entries",
                owner=key,
                order=order,
                start=page,
                cursor=cursor,
                size=size,
                max_size=HEADING_PAGE_LIMIT,
                query=query,
                types=types,
                text=text,
                in_force=in_force,
                after_no=after_no,
            )
            found = await case_window.heading_window(
                session,
                owner,
                actor=actor,
                request=request,
                query=query,
                types=types,
                text=text,
                in_force=in_force,
                after_no=after_no,
            )
            name = case_service.owner_name(owner)
            place = await case_window.position(
                session, found.conditions, request, [row.heading.no for row in found.items]
            )
            return WindowView[OwnedEntryRowView](
                items=[
                    owned_entry_row(
                        name, row.heading, row.target, found.standings.get(row.heading.no)
                    )
                    for row in found.items
                ],
                **position_fields(place),
            )
