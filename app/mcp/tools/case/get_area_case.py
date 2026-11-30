"""Инструмент `get_area_case`: дело области страницами (TRK-876, TRK-877)."""

from app.mcp.arguments import AreaAddressArg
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
from app.services import areas as areas_service


def register(tools: Toolset) -> None:
    """Объявляет `get_area_case`."""
    runtime = tools.runtime

    @tools.tool(title="Get area case", annotations=READ_ONLY)
    async def get_area_case(
        key: AreaAddressArg,
        query: EntryQueryArg = None,
        order: OrderArg = "asc",
        page: PageArg = "first",
        limit: BodiesLimitArg = None,
        cursor: WindowCursorArg = None,
    ) -> OwnerCaseView:
        """Reads the case of one area as whole entries, the area named at the top; its decisions
        and findings show their `status`. Works as `get_project_case` does for a
        project; a cut body goes on with
        `read_project_entries(key=<area address>, nos=[no], body_from=<n>)`.
        """
        async with runtime.call() as (session, actor):
            area = await areas_service.get_area(session, key)
            return await owner_case(
                tools,
                session,
                actor,
                kind="get_area_case",
                case_owner=area,
                owner=OwnerView(address=area.address, title=area.title),
                build=lambda item, standing, titles, files: entry(
                    item, area=area.address, standing=standing, titles=titles, files=files
                ),
                query=query,
                order=order,
                page=page,
                limit=limit,
                cursor=cursor,
            )
