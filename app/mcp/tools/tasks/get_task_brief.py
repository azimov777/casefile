"""Инструмент `get_task_brief`: краткий ответ о задаче (TRK#157, TRK-847).

Шапка карточки, родитель без цели, признаки, `state` и переходы, 200–500 токенов. Полный
ответ — `get_task`; один инструмент — одно действие (TRK/mcp#8), поэтому режима `brief` у
`get_task` нет. Поля те же, что у `TaskBriefRead` в REST (`GET /api/v1/tasks/{key}?brief=true`).
"""

from pydantic import BaseModel

from app.mcp.arguments import TaskKeyArg
from app.mcp.enums import TaskStatusSchema
from app.mcp.tools.tasks.get_task import LinkOtherView, link_other
from app.mcp.tools.tasks.state import TaskBriefCardView, TaskStateView, task_state
from app.mcp.tools.tasks.views import PackageFeaturesView, package_features
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import tasks as tasks_service
from app.services.tasks import TaskPackage


class TaskBriefView(BaseModel):
    """Short task answer, `state` first."""

    state: TaskStateView
    task: TaskBriefCardView
    parent: LinkOtherView | None
    features: PackageFeaturesView
    transitions: list[TaskStatusSchema]


def task_brief(package: TaskPackage) -> TaskBriefView:
    """Краткий ответ из пакета задачи: те же значения, что у `TaskBriefRead` в REST."""
    item = package.task
    return TaskBriefView(
        state=task_state(package),
        task=TaskBriefCardView(
            key=item.key,
            title=item.title,
            status=item.status,
            assignee=item.assignee,
            priority=item.priority,
            area=None if item.area is None else item.area.address,
            version=item.version,
            updated_at=item.updated_at,
        ),
        parent=None if package.parent is None else link_other(package.parent),
        features=package_features(package.features),
        transitions=list(package.transitions),
    )


def register(tools: Toolset) -> None:
    """Объявляет `get_task_brief`."""
    runtime = tools.runtime

    @tools.tool(title="Get task brief", annotations=READ_ONLY)
    async def get_task_brief(key: TaskKeyArg) -> TaskBriefView:
        """Returns where one task stands in a short answer: `state`, a card header with
        `priority`, `area`, `version` and `updated_at`, `parent`, `features` and
        `transitions`; no sections, no lists, no case index. The sections that define the
        task come only with `get_task`.
        """
        async with runtime.call() as (session, actor):
            package = await tasks_service.read_task_package(session, key, actor=actor)
            return task_brief(package)
