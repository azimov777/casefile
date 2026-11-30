"""Инструмент `wait_journal`: записи ленты после номера `after`, с ожиданием новых."""

from typing import Annotated

from pydantic import Field

from app.domain.journal import JOURNAL_START, MAX_TASK_KEYS, MAX_WAIT_SECONDS
from app.mcp.arguments import CursorArg, LimitArg
from app.mcp.tools.case.arguments import EntryTypesArg
from app.mcp.tools.case.entry_pages import EntryPageView, entries_page
from app.mcp.tools.case.views import entry
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import PageView
from app.services import case as case_service
from app.services import files as files_service
from app.services import journal as journal_service

AfterArg = Annotated[
    int,
    Field(
        ge=JOURNAL_START,
        description=(
            "Journal sequence number `seq` to read after; `0` reads from the start. "
            "Entries are permanent: no `seq` is too old"
        ),
    ),
]

JournalTaskArg = Annotated[
    list[str] | str | None,
    Field(
        description=(
            f"Only entries of these tasks: one key or a list of at most {MAX_TASK_KEYS}. "
            "One wait covers all of them, and an entry in any of them ends it. More keys "
            "are refused with `journal_too_many_tasks`, an unknown key with "
            "`task_not_found`"
        ),
        examples=[["TRK-42", "TRK-43"]],
    ),
]

JournalProjectArg = Annotated[
    str | None,
    Field(
        description="Only entries of this project: its own case and the cases of its tasks",
        examples=["TRK"],
    ),
]

TimeoutArg = Annotated[
    float,
    Field(
        description=(
            "Seconds to wait for the first matching entry when none is there yet, at most "
            f"{MAX_WAIT_SECONDS:.0f} (`journal_wait_too_long` beyond); `0` answers at "
            "once. An empty page after the wait means nothing happened and is not an error"
        )
    ),
]


class JournalPageView(PageView[EntryPageView]):
    """One page of journal entries and the head of the journal."""

    head: int = Field(
        description=(
            "Highest `seq` among the entries of this call's selection at the moment of the "
            "answer; `0` when none match. As `after`, it waits only for new entries"
        )
    )


def register(tools: Toolset) -> None:
    """Объявляет `wait_journal`."""
    runtime = tools.runtime

    @tools.tool(title="Wait for journal entries", annotations=READ_ONLY)
    async def wait_journal(
        after: AfterArg = JOURNAL_START,
        task: JournalTaskArg = None,
        project: JournalProjectArg = None,
        types: EntryTypesArg = None,
        timeout: TimeoutArg = 0,
        limit: LimitArg = None,
        cursor: CursorArg = None,
    ) -> JournalPageView:
        """Returns journal entries after the sequence number `after`, waiting for new ones.

        The journal is every case entry of the installation in one stream, task cases
        and project cases alike, in `seq` order; `task`, `project` and `types` narrow
        it. The feed carries nothing from a closed project. The call returns as soon
        as a matching entry appears, and after `timeout` seconds at the latest. The next
        call continues from the `seq` of the last entry received; `head` is the highest
        `seq` of the selection, so `timeout=0` and then `after=head` waits only for new
        entries. Each `refs` item names its target by `title`, as `read_entries` does. A page
        holds 200 entries at most and can end sooner than `limit` by its size, `next_cursor`
        continues it; a cut body (`body_truncated`) is read by its address in `read_entries` or
        `read_project_entries`. With `types=["answer"]` and `task`, one call covers an answer
        expected within `timeout`.

        Entries already filed in one case, by number, are returned by `read_entries` and
        `read_project_entries`.
        """
        async with runtime.call() as (session, actor):
            journal_filter = await journal_service.resolve_filter(
                session, task=task, project=project, types=types
            )
            listed = await journal_service.wait_journal(
                session,
                actor=actor,
                journal_filter=journal_filter,
                after=after,
                cursor=cursor,
                limit=await tools.page_limit(session, limit),
                wait=timeout,
            )
            head = await journal_service.journal_head(
                session, actor=actor, journal_filter=journal_filter
            )
            attached = await files_service.entry_attachments(
                session, [item.entry for item in listed.items]
            )
            titles = await case_service.entry_ref_titles(
                session, [item.entry for item in listed.items], actor=actor
            )
            shown = entries_page(
                listed.items,
                lambda item: entry(
                    item.entry,
                    files=attached.get(item.entry.id),
                    titles=titles,
                    task_key=item.task_key,
                    project_key=item.project_key,
                    area=item.area,
                    discussion=item.discussion,
                ),
                service_cursor=listed.next_cursor,
                cursor_key=lambda view: view.seq,
            )
            return JournalPageView(items=shown.items, next_cursor=shown.next_cursor, head=head)
