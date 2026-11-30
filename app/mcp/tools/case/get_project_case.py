"""Инструмент `get_project_case`: дело проекта страницами (TRK-876, TRK-877)."""

from app.mcp.arguments import ProjectKeyArg
from app.mcp.tools.case.arguments import (
    BodiesLimitArg,
    EntryQueryArg,
    OrderArg,
    PageArg,
    WindowCursorArg,
)
from app.mcp.tools.case.owner_case import OwnerCaseView, OwnerView, owner_case
from app.mcp.tools.case.views import entry
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import projects as projects_service


def register(tools: Toolset) -> None:
    """Объявляет `get_project_case`."""
    runtime = tools.runtime

    @tools.tool(title="Get project case", annotations=READ_ONLY)
    async def get_project_case(
        key: ProjectKeyArg,
        query: EntryQueryArg = None,
        order: OrderArg = "asc",
        page: PageArg = "first",
        limit: BodiesLimitArg = None,
        cursor: WindowCursorArg = None,
    ) -> OwnerCaseView:
        """Reads the case of one project as whole entries, under a header with its title and where
        the page stands in the selection; a decision or finding shows its `status`.
        Entries picked by type, author, number, time or text go in `query`. The rest of a
        body marked by `body_length` is `read_project_entries(key, nos=[no],
        body_from=<characters shown>)`.
        """
        async with runtime.call() as (session, actor):
            project = await projects_service.get_project(session, key)
            return await owner_case(
                tools,
                session,
                actor,
                kind="get_project_case",
                case_owner=project,
                owner=OwnerView(address=project.key, title=project.title),
                build=lambda item, standing, titles, files: entry(
                    item, project_key=project.key, standing=standing, titles=titles, files=files
                ),
                query=query,
                order=order,
                page=page,
                limit=limit,
                cursor=cursor,
            )
