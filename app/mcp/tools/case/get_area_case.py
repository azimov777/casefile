"""Инструмент `get_area_case`: дело области подряд страницами (TRK-876, решение TRK~48#5)."""

from collections.abc import Mapping
from datetime import datetime

from app.db.models.entry import Entry
from app.db.pagination import Page
from app.mcp.arguments import AreaAddressArg, CursorArg, LimitArg
from app.mcp.tools.case.case_pages import LastArg, SinceArg
from app.mcp.tools.case.owner_case import OwnerCaseView, OwnerView, owner_case
from app.mcp.tools.case.views import entry
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import areas as areas_service
from app.services import case as case_service
from app.services.decisions import Standing


def register(tools: Toolset) -> None:
    """Объявляет `get_area_case`."""
    runtime = tools.runtime

    @tools.tool(title="Get area case", annotations=READ_ONLY)
    async def get_area_case(
        key: AreaAddressArg,
        last: LastArg = None,
        since: SinceArg = None,
        limit: LimitArg = None,
        cursor: CursorArg = None,
    ) -> OwnerCaseView:
        """Reads the case of one area as whole entries, the area named at the top beside the
        count of everything filed in it; its decisions and findings show their `status`.

        A call with none of `last`, `since` and `cursor` gives the newest entries, as
        `get_project_case` does for a project, and reads on in the same way.
        """
        async with runtime.call() as (session, actor):
            area = await areas_service.get_area(session, key)

            async def fetch(
                since: datetime | None, newest: bool, size: int
            ) -> tuple[Page[Entry], Mapping[int, Standing]]:
                listed = await case_service.list_project_entries(
                    session,
                    area,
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
                owner=OwnerView(address=area.address, title=area.title),
                total=await case_service.count_owner_entries(session, area),
                build=lambda item, standing, titles, files: entry(
                    item, area=area.address, standing=standing, titles=titles, files=files
                ),
                fetch=fetch,
                last=last,
                since=since,
                limit=limit,
                cursor=cursor,
                latest_by_default=True,
            )
