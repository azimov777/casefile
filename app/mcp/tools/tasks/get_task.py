"""Инструмент `get_task`: пакет преемника — всё о задаче одним вызовом.

Скаляры пакета те же, что у `GET /api/v1/tasks/{key}`; списки, которые могут расти, идут
числом, а перечисляют их отдельные методы (TRK-859, TRK-866): связи — `list_task_links`,
решения задачи — `list_task_decisions`, обсуждения — `list_discussions`, открытые вопросы и
замечания — `list_task_entries`. Дело — шапки пяти последних записей, строками `EntryRowView`
из `app/mcp/tools/case/views.py` (TRK-807, TRK~49#7); опись и тела читает `get_task_case`.
Сводка одна, целиком — `state.last_summary` (TRK-807#12).
"""

from pydantic import BaseModel, Field

from app.domain.links import LinkKind
from app.mcp.arguments import TaskKeyArg
from app.mcp.enums import TaskStatusSchema
from app.mcp.tools.case.views import EntryRowView, entry_row
from app.mcp.tools.tasks.state import PackageStateView, package_state
from app.mcp.tools.tasks.views import PackageFeaturesView, TaskView, package_features, task
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import case as case_service
from app.services import tasks as tasks_service
from app.services.case import HeadingRow
from app.services.links import TaskLink
from app.services.tasks import TaskPackage


class LinkOtherView(BaseModel):
    """Task on the other side of a link."""

    key: str
    title: str
    status: TaskStatusSchema


class RelationsView(BaseModel):
    """Links of the task by number, except the parent, which is the field `parent` and the
    children, counted by status in `state.children`."""

    blocks: int = Field(description="How many tasks this task blocks")
    blocked_by: int = Field(description="How many tasks block this task, closed ones included")
    relates: int = Field(description="How many tasks are linked to this one as `relates`")


def link_other(value: TaskLink) -> LinkOtherView:
    """Задача на другом конце связи: ключ, название и статус — родитель или ребёнок."""
    return LinkOtherView(key=value.other.key, title=value.other.title, status=value.other.status)


def relations(package: TaskPackage) -> RelationsView:
    """Связи задачи числом по видам; родитель — полем `parent` рядом, он у задачи один."""
    return RelationsView(
        blocks=sum(1 for item in package.links if item.kind is LinkKind.BLOCKS),
        blocked_by=sum(1 for item in package.links if item.kind is LinkKind.BLOCKED_BY),
        relates=sum(1 for item in package.links if item.kind is LinkKind.RELATES),
    )


#: Сколько последних записей дела `get_task` показывает шапками (TRK~49#7).
LAST_ENTRIES = 5


# Пакет преемника: всё, что нужно агенту с чистым контекстом, одним вызовом.
class TaskPackageView(BaseModel):
    """Task package."""

    state: PackageStateView
    task: TaskView
    #: Родитель — единственная связь, названная ключом и названием; цели у него здесь нет
    #: (TRK-859): она в его собственном `get_task`.
    parent: LinkOtherView | None
    relations: RelationsView
    decision_count: int = Field(
        description="How many project and area decisions the task relies on",
    )
    features: PackageFeaturesView
    discussion_count: int = Field(description="How many discussions the task is attached to")
    transitions: list[TaskStatusSchema]
    last_entries: list[EntryRowView] = Field(
        description="Lines of the latest entries of the case, up to five, by number"
    )


def task_package(package: TaskPackage, rows: list[HeadingRow]) -> TaskPackageView:
    """Пакет преемника: всё, что нужно агенту с чистым контекстом, одним вызовом.

    Скаляры совпадают с `GET /api/v1/tasks/{key}`, а списки свёрнуты в числа, и тест сверки
    `package_as_mcp` сворачивает REST так же. `rows` — строки последних записей дела.
    """
    return TaskPackageView(
        state=package_state(package),
        task=task(package.task),
        parent=None if package.parent is None else link_other(package.parent),
        relations=relations(package),
        decision_count=len(package.decisions),
        features=package_features(package.features),
        discussion_count=len(package.discussions),
        transitions=list(package.transitions),
        last_entries=[entry_row(row.heading, row.target) for row in rows],
    )


def register(tools: Toolset) -> None:
    """Объявляет `get_task`."""
    runtime = tools.runtime

    @tools.tool(title="Get task", annotations=READ_ONLY)
    async def get_task(key: TaskKeyArg) -> TaskPackageView:
        """Returns one task in a single call: `state`, card, `parent`, computed features and
        transition targets, and `last_entries`, the lines of the latest five entries of the case
        without bodies. Every list that can grow comes as a number, and the method that lists
        it is named below.

        Counts and the methods that list them:
        - open questions `features.open_questions` live in discussions: `list_discussions(task=key)`
          names each with its `open_questions`, a question is read by
          `read_project_entries(key="TRK~7", types=["question", "answer"])`; remarks without a
          resolution `features.open_remarks`: `list_task_entries(key, open=true)`;
        - discussions `discussion_count`: their conclusions set the work of the task with its
          sections: `list_discussions(task=key)` names the latest `conclusion` of each, its
          body is `read_project_entries(key="TRK~7", nos=[<no>])`;
        - links `relations` and the open blockers `state.blockers`, of them
          `state.hidden_blockers` in a closed project: `list_task_links(key)`; children by
          status are in `state.children`;
        - project and area decisions the task relies on `decision_count`:
          `list_task_decisions(key)`;
        - entries filed after the sections were last edited `state.decisions_after_card`:
          `list_task_entries(key, types=["decision"], after_no=<no>)`, and
          `state.discussions_after_card`, conclusions and answers of people among them.

        `state` is computed on read: last transition with its reason, an open `warning` and
        the one latest summary, with its `no`; a part cut at its limit is named in `cut`, and
        `read_entries(key, nos=[no])` gives it whole in `payload`. A fact stands once: the
        status is `task.status`, blocked means `state.blockers` above 0. Bodies
        and the rest of the case come from `get_task_case(key, page="last")` and
        `read_entries`; `last_entries` lines are the rows `list_task_entries` gives.
        `transitions` lists the table's targets, not moves checked in advance: `transition`
        checks them. `in_progress` is open when `state.blockers`, `deferred` and
        `open_blocking_questions` say so.
        """
        async with runtime.call() as (session, actor):
            package = await tasks_service.read_task_package(session, key, actor=actor)
            return task_package(
                package,
                await case_service.heading_rows(
                    session, package.index[-LAST_ENTRIES:], actor=actor
                ),
            )
