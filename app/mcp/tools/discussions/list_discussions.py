"""Инструмент `list_discussions`: обсуждения проекта строкой — адрес, название, статус, ход."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field

from app.db.models.entry import Entry
from app.db.pagination import MIN_PAGE_SIZE, InvalidPageSizeError
from app.db.repositories.discussions import DiscussionRow
from app.domain.discussions import DiscussionStatus, DiscussionTurn
from app.mcp.arguments import CursorArg, LimitArg
from app.mcp.enums import DiscussionStatusSchema, DiscussionTurnSchema
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import PageView, page
from app.services import discussions as discussions_service
from app.services import projects as projects_service
from app.services import tasks as tasks_service

ProjectFilterArg = Annotated[
    str | None,
    Field(
        description=(
            "Only this project's discussions; an archived project's only when named here. "
            "An unknown key is refused with `project_not_found`"
        ),
    ),
]
StatusFilterArg = Annotated[
    DiscussionStatusSchema | None, Field(description="Only open or only closed discussions")
]
TurnFilterArg = Annotated[
    DiscussionTurnSchema | None,
    Field(description="Only discussions with this turn"),
]
TaskFilterArg = Annotated[
    str | None,
    Field(
        description=(
            "Only discussions this task is attached to. An unknown key is refused with "
            "`task_not_found`"
        ),
    ),
]
TextFilterArg = Annotated[
    str | None,
    Field(description="Only discussions whose title contains this text, ignoring case"),
]


#: Наибольшая страница (TRK-866): строка на пределах — адрес, название 255, число, итог с
#: названием 255 и оболочка; граница B = R + N × (L + e) ≤ W = 35 000 (TRK/mcp#85, раздел 4).
#: Замер строки и N держит `tests/test_mcp_discussions.py`.
MAX_DISCUSSIONS_PAGE = 48


class ConclusionRefView(BaseModel):
    """Latest conclusion of a discussion by its number in that discussion's case."""

    no: int
    title: str


# Строка списка уже строки REST (`DiscussionRead`): адрес вместо ключа проекта с номером,
# без авторов, времени создания и правки. Привязанные задачи — числом (TRK-854, правило 3),
# читаются `search_tasks(query="discussion: TRK~N")`; итог — номером и названием, тело и дело —
# `read_project_entries` по адресу. Статус и ход строками: перечисление встало бы в схему
# копией.
class DiscussionRowView(BaseModel):
    """Discussion in one line."""

    address: str
    title: str
    status: str = Field(description="`open` or `closed`")
    turn: str | None = Field(
        description=(
            "`human`: a question has no answer; `agent`: an answer or a person's entry "
            "follows the latest conclusion; else `null`"
        )
    )
    open_questions: int
    tasks: int = Field(description="Number of attached tasks")
    closed_at: datetime | None
    conclusion: ConclusionRefView | None = Field(
        description="Latest conclusion: it sets the work of the attached tasks; `null` without"
    )


def discussion_row(row: DiscussionRow, conclusion: Entry | None) -> DiscussionRowView:
    """Строка `list_discussions`."""
    item = row.discussion
    return DiscussionRowView(
        address=item.address,
        title=item.title,
        status=item.status.value,
        turn=None if row.turn is None else row.turn.value,
        open_questions=row.open_questions,
        tasks=row.tasks,
        closed_at=item.closed_at,
        conclusion=None
        if conclusion is None
        else ConclusionRefView(no=conclusion.no, title=conclusion.title),
    )


def register(tools: Toolset) -> None:
    """Объявляет `list_discussions`."""
    runtime = tools.runtime

    @tools.tool(title="List discussions", annotations=READ_ONLY)
    async def list_discussions(
        project: ProjectFilterArg = None,
        status: StatusFilterArg = None,
        turn: TurnFilterArg = None,
        task: TaskFilterArg = None,
        text: TextFilterArg = None,
        limit: LimitArg = None,
        cursor: CursorArg = None,
    ) -> PageView[DiscussionRowView]:
        """Lists discussions, oldest first, one page at a time: address, title, status,
        turn, number of unanswered questions, number of attached tasks, closing time and
        the latest `conclusion` (`no`, `title`). `limit` is at most 48 here. Filters combine.
        A discussion's case and the body of a conclusion are read with
        `read_project_entries(key="TRK~N", nos=[<conclusion no>])`; its attached tasks are
        read with `search_tasks(query="discussion: TRK~N")`.
        """
        async with runtime.call() as (session, actor):
            size = await tools.page_limit(session, limit)
            if not MIN_PAGE_SIZE <= size <= MAX_DISCUSSIONS_PAGE:
                if limit:
                    raise InvalidPageSizeError(
                        details={
                            "limit": size,
                            "min": MIN_PAGE_SIZE,
                            "max": MAX_DISCUSSIONS_PAGE,
                        }
                    )
                size = MAX_DISCUSSIONS_PAGE
            listed = await discussions_service.list_discussions(
                session,
                actor=actor,
                project=None
                if project is None
                else await projects_service.get_project(session, project),
                status=None if status is None else DiscussionStatus(status),
                turn=None if turn is None else DiscussionTurn(turn),
                task=None if task is None else await tasks_service.get_task(session, task),
                text=text,
                limit=size,
                cursor=cursor,
            )
            conclusions = await discussions_service.last_conclusions(
                session, [row.discussion for row in listed.items]
            )
            return page(
                (discussion_row(row, conclusions.get(row.discussion.id)) for row in listed.items),
                next_cursor=listed.next_cursor,
            )
