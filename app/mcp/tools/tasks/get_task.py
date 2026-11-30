"""Инструмент `get_task`: пакет преемника — всё о задаче одним вызовом.

Скаляры пакета те же, что у `GET /api/v1/tasks/{key}`; списки, которые могут расти, идут
числом, а перечисляют их отдельные методы (TRK-859, TRK-866): связи — `list_task_links`,
решения задачи — `list_task_decisions`, обсуждения — `list_discussions`, открытые вопросы и
замечания — `list_task_entries`. Опись дела — строками из `app/mcp/tools/case/views.py`.
"""

from collections.abc import Mapping
from typing import Annotated

import pydantic_core
from mcp_types import CallToolResult, TextContent
from pydantic import BaseModel, Field

from app.db.models.entry import Entry
from app.domain.links import LinkKind
from app.mcp.arguments import TaskKeyArg
from app.mcp.enums import TaskStatusSchema
from app.mcp.tools.case.views import EntryView, HeadingView, entry, heading
from app.mcp.tools.tasks.state import TaskBriefCardView, TaskStateView, task_state
from app.mcp.tools.tasks.views import FeaturesView, TaskView, features, task
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import case as case_service
from app.services import tasks as tasks_service
from app.services.links import TaskLink
from app.services.tasks import TaskPackage


class LinkOtherView(BaseModel):
    """Task on the other side of a link."""

    key: str
    title: str
    status: TaskStatusSchema


class RelationsView(BaseModel):
    """Links of the task by number, except the parent, which is the field `parent`."""

    child_count: int = Field(description="How many children the task has")
    blocks: int = Field(description="How many tasks this task blocks")
    blocked_by: int = Field(description="How many tasks block this task, closed ones included")
    relates: int = Field(description="How many tasks are linked to this one as `relates`")


def link_other(value: TaskLink) -> LinkOtherView:
    """Задача на другом конце связи: ключ, название и статус — родитель или ребёнок."""
    return LinkOtherView(key=value.other.key, title=value.other.title, status=value.other.status)


def relations(package: TaskPackage) -> RelationsView:
    """Связи задачи числом по видам; родитель — полем `parent` рядом, он у задачи один."""
    return RelationsView(
        child_count=len(package.children),
        blocks=sum(1 for item in package.links if item.kind is LinkKind.BLOCKS),
        blocked_by=sum(1 for item in package.links if item.kind is LinkKind.BLOCKED_BY),
        relates=sum(1 for item in package.links if item.kind is LinkKind.RELATES),
    )


# Пакет преемника: всё, что нужно агенту с чистым контекстом, одним вызовом.
class TaskPackageView(BaseModel):
    """Task package, `state` first; `brief=true` leaves out all but the fields it names."""

    state: TaskStateView
    task: TaskView | TaskBriefCardView
    #: Родитель — единственная связь, названная ключом и названием; цели у него здесь нет
    #: (TRK-859): она в его собственном `get_task`.
    parent: LinkOtherView | None
    #: Поля ниже в кратком ответе отсутствуют (`brief=true`), поэтому в схеме не обязательны.
    relations: RelationsView = Field(default=None)  # type: ignore[assignment]
    decision_count: int = Field(
        default=None,  # type: ignore[assignment]
        description="How many project and area decisions the task relies on",
    )
    features: FeaturesView
    summary: EntryView | None = None
    discussion_count: int = Field(
        default=None,  # type: ignore[assignment]
        description="How many discussions the task is attached to",
    )
    transitions: list[TaskStatusSchema]
    index: list[HeadingView] = Field(default=None)  # type: ignore[assignment]


def task_package(package: TaskPackage, titles: Mapping[str, str] | None = None) -> TaskPackageView:
    """Пакет преемника: всё, что нужно агенту с чистым контекстом, одним вызовом.

    Скаляры совпадают с `GET /api/v1/tasks/{key}`, а списки свёрнуты в числа, и тест сверки
    `package_as_mcp` сворачивает REST так же.
    """
    key = package.task.key
    return TaskPackageView(
        state=task_state(package),
        task=task(package.task),
        parent=None if package.parent is None else link_other(package.parent),
        relations=relations(package),
        decision_count=len(package.decisions),
        features=features(package.features),
        summary=None
        if package.summary is None
        else entry(package.summary, task_key=key, titles=titles),
        discussion_count=len(package.discussions),
        transitions=list(package.transitions),
        index=[heading(item) for item in package.index],
    )


def brief_package(package: TaskPackage) -> CallToolResult:
    """Краткий ответ `brief=true`: шапка, родитель без цели, признаки, `state`, переходы.

    Поля, которых в кратком ответе нет, не присылаются вовсе, а не пустыми: ключ с `null`
    стоил бы токенов, ради которых режим и заведён. Ответ собирается вручную, потому что
    SDK сериализует модель с её умолчаниями; форму он по-прежнему сверяет со схемой. Текст —
    компактный JSON без отступов: ради токенов режим и заведён, а отступ в два пробела
    прибавляет к краткому ответу четверть.
    """
    item = package.task
    data = {
        "state": task_state(package),
        "task": TaskBriefCardView(
            key=item.key,
            title=item.title,
            status=item.status,
            assignee=item.assignee,
            priority=item.priority,
            area=None if item.area is None else item.area.address,
            version=item.version,
            updated_at=item.updated_at,
        ),
        "parent": None if package.parent is None else link_other(package.parent),
        "features": features(package.features),
        "transitions": list(package.transitions),
    }
    structured = pydantic_core.to_jsonable_python(data)
    text = pydantic_core.to_json(data).decode()
    return CallToolResult(
        content=[TextContent(type="text", text=text)], structured_content=structured
    )


def package_entries(package: TaskPackage) -> list[Entry]:
    """Записи, которые пакет отдаёт целиком: у их ссылок берутся названия целей."""
    return [] if package.summary is None else [package.summary]


BriefArg = Annotated[
    bool,
    Field(description="`true`: `state`, a short header, `parent`, `features`, `transitions` only"),
]


def register(tools: Toolset) -> None:
    """Объявляет `get_task`."""
    runtime = tools.runtime

    @tools.tool(title="Get task", annotations=READ_ONLY)
    async def get_task(key: TaskKeyArg, brief: BriefArg = False) -> TaskPackageView:
        """Returns one task in a single call: `state` first, card, `parent`, computed features,
        latest summary, case index and transition targets. Every list that can grow comes as a
        number, and the method that lists it is named below. `brief=true` returns `state`, a
        short `task` header, `parent`, `features` and `transitions` only.

        Counts and the methods that list them:
        - open questions `features.open_questions` and remarks without a resolution
          `features.open_remarks`: `list_task_entries(key, open=true)`;
        - discussions `discussion_count`: their conclusions set the work of the task with its
          sections: `list_discussions(task=key)` names the latest `conclusion` of each, its
          body is `read_project_entries(key="TRK~7", nos=[<no>])`;
        - links `relations` (`child_count`, `blocks`, `blocked_by`, `relates`) and the open
          blockers `state.blockers`, of them `state.hidden_blockers` in a closed project:
          `list_task_links(key)`; children by status are in `state.children`;
        - project and area decisions the task relies on `decision_count`:
          `list_task_decisions(key)`;
        - entries filed after the sections were last edited `state.decisions_after_card`:
          `list_task_entries(key, types=["decision"], after_no=<no>)`, and
          `state.discussions_after_card`, conclusions and answers of people among them.

        `state` is computed on read: last transition with its reason, parts of the latest
        summary, entries after it. `parent` is the one parent, `null` at the top.

        The summary covers the case up to its own `no`: later entries come from
        `read_entries` with `after_no`; each of its `refs` has the target's `title`.
        `transitions` lists the table's targets, not moves checked in advance: `transition`
        checks them. `in_progress` is open when `blocked`, `deferred` and
        `open_blocking_questions` say so.
        """
        async with runtime.call() as (session, actor):
            package = await tasks_service.read_task_package(session, key, actor=actor)
            if brief:
                return brief_package(package)  # type: ignore[return-value]
            return task_package(
                package,
                await case_service.entry_ref_titles(session, package_entries(package), actor=actor),
            )
