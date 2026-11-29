"""Инструмент `list_task_links`: связи задачи строками — ключ, вид со стороны задачи, название.

`get_task` называет связи числом (TRK-859), а перечисляет их этот инструмент. Имя —
предложение: утверждает его владелец или TRK-803.
"""

from pydantic import BaseModel, Field

from app.domain.tasks import MAX_TITLE_LENGTH
from app.mcp.arguments import TaskKeyArg
from app.mcp.enums import LinkKindSchema, TaskStatusSchema
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import tasks as tasks_service
from app.services.links import TaskLink


class TaskLinkLineView(BaseModel):
    """One link of the task: the task on the other side, named by its title."""

    key: str = Field(description="Key of the task on the other side of the link")
    kind: LinkKindSchema = Field(
        description=(
            "Role of the asked task toward `key`: `parent` means the asked task is the "
            "parent of `key`, `child` that it is the child of `key`; `blocks`, `blocked_by`, "
            "`relates` read the same way"
        )
    )
    title: str = Field(description=f"Title of `key`, up to {MAX_TITLE_LENGTH} characters")
    status: TaskStatusSchema = Field(
        description="Status of `key`: tells an open blocker from a closed one without a read"
    )


class TaskLinksView(BaseModel):
    """Every link of a task, in the order they were made."""

    links: list[TaskLinkLineView]


def line(value: TaskLink) -> TaskLinkLineView:
    """Связь строкой: ключ другой задачи, вид со стороны спрашиваемой, название и статус."""
    return TaskLinkLineView(
        key=value.other.key,
        kind=value.kind,
        title=value.other.title,
        status=value.other.status,
    )


def register(tools: Toolset) -> None:
    """Объявляет `list_task_links`."""
    runtime = tools.runtime

    @tools.tool(title="List task links", annotations=READ_ONLY)
    async def list_task_links(key: TaskKeyArg) -> TaskLinksView:
        """Lists the links of one task, one line each: `key` and `title` of the task on the
        other side, `kind` and `status`.

        `kind` is the role of the asked task: a task that blocks another sees `blocks`,
        the blocked one sees `blocked_by`; the children of a task are its lines with `parent`,
        its own parent is the line with `child`. `get_task` shows how many links there are
        (`parent`, `relations`); the answer holds all of them and is never paged. Open a
        linked task with `get_task`.
        """
        async with runtime.call() as (session, actor):
            links = await tasks_service.read_task_links(session, key, actor=actor)
            return TaskLinksView(links=[line(item) for item in links])
