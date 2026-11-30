"""Инструмент `get_discussion_case`: дело обсуждения подряд страницами (TRK-876, решение
TRK~48#5)."""

from collections.abc import Mapping
from datetime import datetime

from app.db.models.entry import Entry
from app.db.pagination import Page
from app.mcp.arguments import CursorArg, DiscussionAddressArg, LimitArg
from app.mcp.tools.case.case_pages import LastArg, SinceArg
from app.mcp.tools.case.owner_case import OwnerCaseView, OwnerView, owner_case
from app.mcp.tools.case.views import entry
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import case as case_service
from app.services import discussions as discussions_service
from app.services.decisions import Standing


def register(tools: Toolset) -> None:
    """Объявляет `get_discussion_case`."""
    runtime = tools.runtime

    @tools.tool(title="Get discussion case", annotations=READ_ONLY)
    async def get_discussion_case(
        key: DiscussionAddressArg,
        last: LastArg = None,
        since: SinceArg = None,
        limit: LimitArg = None,
        cursor: CursorArg = None,
    ) -> OwnerCaseView:
        """Reads the case of one discussion from its first entry to its last, each in full,
        under a header with the discussion's title and the number of entries.

        `next_cursor` leads to later entries, `last` begins from the latest ones instead,
        and `since` skips what was filed before that date.
        """
        async with runtime.call() as (session, actor):
            discussion = await discussions_service.get_discussion(session, key)

            async def fetch(
                since: datetime | None, newest: bool, size: int
            ) -> tuple[Page[Entry], Mapping[int, Standing]]:
                listed = await case_service.list_discussion_entries(
                    session,
                    discussion,
                    actor=actor,
                    since=since,
                    newest=newest,
                    limit=size,
                    cursor=cursor,
                )
                return listed, {}

            return await owner_case(
                tools,
                session,
                actor,
                owner=OwnerView(address=discussion.address, title=discussion.title),
                total=await case_service.count_discussion_entries(session, discussion),
                build=lambda item, standing, titles, files: entry(
                    item, discussion=discussion.address, titles=titles, files=files
                ),
                fetch=fetch,
                last=last,
                since=since,
                limit=limit,
                cursor=cursor,
                latest_by_default=False,
            )
