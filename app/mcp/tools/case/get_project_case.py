"""Инструмент `get_project_case`: дело проекта подряд страницами (TRK-876, решение TRK~48#5)."""

from collections.abc import Mapping
from datetime import datetime

from app.db.models.entry import Entry
from app.db.pagination import Page
from app.mcp.arguments import CursorArg, LimitArg, ProjectKeyArg
from app.mcp.tools.case.case_pages import LastArg, SinceArg
from app.mcp.tools.case.owner_case import OwnerCaseView, OwnerView, owner_case
from app.mcp.tools.case.views import entry
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import case as case_service
from app.services import projects as projects_service
from app.services.decisions import Standing


def register(tools: Toolset) -> None:
    """Объявляет `get_project_case`."""
    runtime = tools.runtime

    @tools.tool(title="Get project case", annotations=READ_ONLY)
    async def get_project_case(
        key: ProjectKeyArg,
        last: LastArg = None,
        since: SinceArg = None,
        limit: LimitArg = None,
        cursor: CursorArg = None,
    ) -> OwnerCaseView:
        """Reads the case of one project in full entries under a header with the project's
        title and the number of entries; a decision or finding shows its `status`.

        The case holds hundreds of entries, so without `last`, `since` or `cursor` the page
        is the newest ones and `next_cursor` leads back to older ones, while `since` alone
        starts at that date and moves forward. Entries picked by type, number, status or text
        come from `read_project_entries`.
        """
        async with runtime.call() as (session, actor):
            project = await projects_service.get_project(session, key)

            async def fetch(
                since: datetime | None, newest: bool, size: int
            ) -> tuple[Page[Entry], Mapping[int, Standing]]:
                listed = await case_service.list_project_entries(
                    session,
                    project,
                    actor=actor,
                    since=since,
                    newest=newest,
                    limit=size,
                    cursor=cursor,
                )
                return listed, listed.standings

            return await owner_case(
                tools,
                session,
                actor,
                owner=OwnerView(address=project.key, title=project.title),
                total=await case_service.count_owner_entries(session, project),
                build=lambda item, standing, titles, files: entry(
                    item, project_key=project.key, standing=standing, titles=titles, files=files
                ),
                fetch=fetch,
                last=last,
                since=since,
                limit=limit,
                cursor=cursor,
                latest_by_default=True,
            )
