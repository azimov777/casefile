"""Инструмент `list_task_links`: связи задачи строками — ключ, вид со стороны задачи, название.

`get_task` называет связи числом (TRK-859), а перечисляет их этот инструмент. Имя —
предложение: утверждает его владелец или TRK-803.
"""

from pydantic import BaseModel, Field

from app.db.pagination import MIN_PAGE_SIZE, InvalidPageSizeError
from app.domain.tasks import MAX_TITLE_LENGTH
from app.mcp.arguments import CursorArg, LimitArg, TaskKeyArg
from app.mcp.enums import LinkKindSchema, TaskStatusSchema
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import PageView, page
from app.services import tasks as tasks_service
from app.services.links import TaskLink


class TaskLinkLineView(BaseModel):
    """One link of the task: the task on the other side, named by its title."""

    key: str = Field(description="Key of the other task: the one on the other side of the link")
    this_task_is: LinkKindSchema = Field(
        description=(
            "Role of the asked task toward `key`, read as «this task <role> key»: `blocks` "
            "means the asked task blocks `key`, `blocked_by` that `key` blocks it, `parent` "
            "that it is the parent of `key`, `child` that it is the child of `key`, `relates` "
            "that the two are related"
        )
    )
    title: str = Field(description=f"Title of `key`, up to {MAX_TITLE_LENGTH} characters")
    status: TaskStatusSchema = Field(
        description="Status of `key`: tells an open blocker from a closed one without a read"
    )


#: Наибольшая страница (TRK-859), размер П1 по правилу TRK-857#15: граница ответа
#: B = R + N × (L + e), W = 35 000 (при W = 38 000 N больше; берётся меньшее). Строка:
#: ключ 36, вид `blocked_by`, название 255, статус `in_progress` и оболочка. Расчёт
#: TRK-857#15 даёт L + e = 344 и N = 101; замер на коде ветки — около 358 знаков на строку
#: с полем `this_task_is` (тест страницы), поэтому N = 97. Длина — в знаках
#: компактного JSON `structuredContent`; экранирование и текстовый блок вариантов вопроса
#: TRK~39#2 в расчёт не входят.
MAX_LINKS_PAGE = 97  # то же число названо в описании инструмента


def line(value: TaskLink) -> TaskLinkLineView:
    """Связь строкой: ключ другой задачи, вид со стороны спрашиваемой, название и статус."""
    return TaskLinkLineView(
        key=value.other.key,
        this_task_is=value.kind,
        title=value.other.title,
        status=value.other.status,
    )


def register(tools: Toolset) -> None:
    """Объявляет `list_task_links`."""
    runtime = tools.runtime

    @tools.tool(title="List task links", annotations=READ_ONLY)
    async def list_task_links(
        key: TaskKeyArg, limit: LimitArg = None, cursor: CursorArg = None
    ) -> PageView[TaskLinkLineView]:
        """Lists the links of one task, one page at a time, oldest link first: `key` and
        `title` of the other task, `this_task_is` and `status`. `limit` is at most 97 here;
        a larger one is refused with `invalid_page_size`.

        `this_task_is` is the role of the asked task, not of `key`: «this task blocks `key`»
        is `blocks`, «this task is blocked by `key`» is `blocked_by`; the children of the
        asked task are its lines with `parent`, its own parent is the line with `child`.
        `get_task` shows how many links there are (`parent`, `relations`). Open a linked
        task with `get_task`.
        """
        async with runtime.call() as (session, actor):
            size = await tools.page_limit(session, limit)
            if not MIN_PAGE_SIZE <= size <= MAX_LINKS_PAGE:
                if limit:
                    raise InvalidPageSizeError(
                        details={"limit": size, "min": MIN_PAGE_SIZE, "max": MAX_LINKS_PAGE}
                    )
                size = MAX_LINKS_PAGE
            found = await tasks_service.read_task_links(
                session, key, actor=actor, limit=size, cursor=cursor
            )
            return page((line(item) for item in found.items), next_cursor=found.next_cursor)
