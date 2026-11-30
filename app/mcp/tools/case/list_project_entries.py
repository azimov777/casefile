"""Инструмент `list_project_entries`: опись дела проекта или области страницами, без тел."""

from app.domain.case import HEADING_PAGE_LIMIT
from app.mcp.arguments import CaseOwnerKeyArg, CursorArg, LimitArg
from app.mcp.tools.case.arguments import AfterNoArg, EntryTextArg, EntryTypesArg, InForceArg
from app.mcp.tools.case.views import OwnedEntryRowView, owned_entry_row
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import CountedPageView
from app.services import areas as areas_service
from app.services import case as case_service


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
        limit: LimitArg = None,
        cursor: CursorArg = None,
    ) -> CountedPageView[OwnedEntryRowView]:
        """Lists the entries of a project's or area's case by pages, without bodies, in
        number order: the decisions and findings in force, the rest of the case, or both.

        A row is `ref`, `no`, `type`, `author`, `created_at` and `title`, with `target` where
        the entry names one, and on a decision or finding `status` and the number that
        superseded it in `superseded_by`. `types=["decision"]` with `in_force=true` lists the
        decisions that set the work; `in_force=false` lists those out of force.

        A page holds up to 44 rows: `limit` above 44 gets `invalid_page_size`.

        Filters combine with `and`; `text` looks in titles and bodies. `total` is the number of
        all entries the filters match at the moment of reading, `next_cursor: null` means the
        last page of that moment. Entry bodies come from `read_project_entries`.
        """
        async with runtime.call() as (session, actor):
            owner = await areas_service.get_owner(session, key)
            size = await tools.page_limit(session, limit)
            if not limit:
                size = min(size, HEADING_PAGE_LIMIT)
            listed = await case_service.list_project_headings(
                session,
                owner,
                actor=actor,
                types=types,
                text=text,
                in_force=in_force,
                after_no=after_no,
                limit=size,
                cursor=cursor,
            )
            name = case_service.owner_name(owner)
            return CountedPageView(
                items=[
                    owned_entry_row(
                        name, row.heading, row.target, listed.standings.get(row.heading.no)
                    )
                    for row in listed.items
                ],
                next_cursor=listed.next_cursor,
                total=listed.total or 0,
            )
