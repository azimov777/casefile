"""Инструмент `get_discussion_case`: дело обсуждения страницами (TRK-876, TRK-877)."""

from app.mcp.arguments import DiscussionAddressArg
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
from app.services import discussions as discussions_service


def register(tools: Toolset) -> None:
    """Объявляет `get_discussion_case`."""
    runtime = tools.runtime

    @tools.tool(title="Get discussion case", annotations=READ_ONLY)
    async def get_discussion_case(
        key: DiscussionAddressArg,
        query: EntryQueryArg = None,
        order: OrderArg = "asc",
        page: PageArg = "first",
        limit: BodiesLimitArg = None,
        cursor: WindowCursorArg = None,
    ) -> OwnerCaseView:
        """Reads the case of one discussion from its opening to its conclusions, each entry in
        full, under a header with the discussion's title. A cut body reads on with
        `read_project_entries(key, body_from=<offset>, nos=[no])`.
        """
        async with runtime.call() as (session, actor):
            discussion = await discussions_service.get_discussion(session, key)
            return await owner_case(
                tools,
                session,
                actor,
                kind="get_discussion_case",
                case_owner=discussion,
                owner=OwnerView(address=discussion.address, title=discussion.title),
                build=lambda item, standing, titles, files: entry(
                    item,
                    discussion=discussion.address,
                    standing=standing,
                    titles=titles,
                    files=files,
                ),
                query=query,
                order=order,
                page=page,
                limit=limit,
                cursor=cursor,
            )
