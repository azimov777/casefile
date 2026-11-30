"""Инструмент `get_task`: пакет преемника — всё о задаче одним вызовом.

Пакет совпадает с `GET /api/v1/tasks/{key}` поле в поле; связи — числом (`relations`), их
список даёт `list_task_links`; опись дела — строками из `app/mcp/tools/case/views.py`.
"""

from collections.abc import Mapping
from typing import Annotated

import pydantic_core
from mcp_types import CallToolResult, TextContent
from pydantic import BaseModel, Field

from app.db.models.entry import Entry
from app.domain.links import LinkKind
from app.mcp.arguments import TaskKeyArg
from app.mcp.enums import DecisionStatusSchema, TaskStatusSchema
from app.mcp.tools.case.views import EntryView, HeadingView, entry, heading
from app.mcp.tools.tasks.state import TaskBriefCardView, TaskStateView, task_state
from app.mcp.tools.tasks.views import FeaturesView, TaskView, features, task
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import case as case_service
from app.services import tasks as tasks_service
from app.services.decisions import CitedDecision, DecisionRef
from app.services.discussions import TaskDiscussion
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


class DecisionRefView(BaseModel):
    """Project or area decision named by its reference."""

    ref: str = Field(
        description="Address of the `decision` entry in its project's or area's case",
        examples=["TRK#15"],
    )
    title: str
    status: DecisionStatusSchema


class CitedDecisionView(DecisionRefView):
    """Project or area decision the task relies on, with its status computed on read."""

    superseded_by: DecisionRefView | None = Field(
        description=(
            "The later decision that named this one in `supersedes`, with its own status; "
            "`null` while this one is in force"
        )
    )


def decision_ref(value: DecisionRef) -> DecisionRefView:
    """Решение, названное ссылкой: адрес, заголовок и статус."""
    return DecisionRefView(ref=value.ref, title=value.title, status=value.status)


def cited_decision(value: CitedDecision) -> CitedDecisionView:
    """Решение, на которое ссылается задача, и его преемник — тот же набор, что в REST."""
    return CitedDecisionView(
        ref=value.ref,
        title=value.title,
        status=value.status,
        superseded_by=None if value.superseded_by is None else decision_ref(value.superseded_by),
    )


# Обсуждение в пакете: адрес, название, статус и чей ход строками — перечисление
# встало бы в схему копией, а смысл значений сказан в описании `turn`. Записи — та же
# `EntryView`, что у вопросов и сводки: её форма в `outputSchema` уже есть.
class TaskDiscussionView(BaseModel):
    """Discussion the task is attached to."""

    address: str
    title: str
    status: str = Field(description="`open` or `closed`")
    turn: str | None = Field(
        description=(
            "`human`: a question has no answer; `agent`: an answer or a person's entry "
            "follows the latest conclusion; else `null`"
        )
    )
    open_questions: list[EntryView]
    conclusion: EntryView | None = Field(description="Latest conclusion")


def task_discussion(
    value: TaskDiscussion, titles: Mapping[str, str] | None = None
) -> TaskDiscussionView:
    """Обсуждение в пакете преемника — тот же набор полей, что `TaskDiscussionRead` в REST."""
    address = value.discussion.address
    return TaskDiscussionView(
        address=address,
        title=value.discussion.title,
        status=value.discussion.status.value,
        turn=None if value.turn is None else value.turn.value,
        open_questions=[
            entry(item, discussion=address, titles=titles) for item in value.open_questions
        ],
        conclusion=None
        if value.conclusion is None
        else entry(value.conclusion, discussion=address, titles=titles),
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
    decisions: list[CitedDecisionView] = Field(
        default=None,  # type: ignore[assignment]
        description=(
            "Project and area decisions the task relies on, in the order of its `decisions` "
            "field. The other decisions in force of a project or area are listed by "
            "`get_project`"
        ),
    )
    features: FeaturesView
    summary: EntryView | None = None
    questions: list[EntryView] = Field(default=None)  # type: ignore[assignment]
    remarks: list[EntryView] = Field(default=None)  # type: ignore[assignment]
    discussions: list[TaskDiscussionView] = Field(
        default=None,  # type: ignore[assignment]
        description=(
            "Discussions the task is attached to, by address. Their answers, entries of "
            "people and latest conclusions set the work together with the sections"
        ),
    )
    transitions: list[TaskStatusSchema]
    index: list[HeadingView] = Field(default=None)  # type: ignore[assignment]


def task_package(package: TaskPackage, titles: Mapping[str, str] | None = None) -> TaskPackageView:
    """Пакет преемника: всё, что нужно агенту с чистым контекстом, одним вызовом.

    Совпадает с `GET /api/v1/tasks/{key}` поле в поле, и это проверяется тестом. Не
    ради красоты: агент и человек обязаны видеть одну и ту же задачу, иначе разбор
    «почему агент решил иначе, чем показывал интерфейс» упирается в два разных ответа.
    """
    key = package.task.key
    return TaskPackageView(
        state=task_state(package.state),
        task=task(package.task),
        parent=None if package.parent is None else link_other(package.parent),
        relations=relations(package),
        decisions=[cited_decision(item) for item in package.decisions],
        features=features(package.features),
        summary=None
        if package.summary is None
        else entry(package.summary, task_key=key, titles=titles),
        questions=[entry(question, task_key=key, titles=titles) for question in package.questions],
        remarks=[entry(remark, task_key=key, titles=titles) for remark in package.remarks],
        discussions=[task_discussion(item, titles) for item in package.discussions],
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
        "state": task_state(package.state),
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
    found = [*package.questions, *package.remarks]
    if package.summary is not None:
        found.append(package.summary)
    for discussion in package.discussions:
        found.extend(discussion.open_questions)
        if discussion.conclusion is not None:
            found.append(discussion.conclusion)
    return found


BriefArg = Annotated[
    bool,
    Field(description="`true`: `state`, a short header, `parent`, `features`, `transitions` only"),
]


def register(tools: Toolset) -> None:
    """Объявляет `get_task`."""
    runtime = tools.runtime

    @tools.tool(title="Get task", annotations=READ_ONLY)
    async def get_task(key: TaskKeyArg, brief: BriefArg = False) -> TaskPackageView:
        """Returns everything about one task in a single call: `state` first, card, the
        parent and the number of its other links, the project and area decisions it relies on,
        computed features, latest summary, open questions of its case, unresolved remarks,
        the discussions it is attached to, case index and transition targets.

        `state` is computed on read: last transition with its reason, parts of the latest
        summary, entries after it, open questions of the case and of its discussions,
        remarks, blockers, children by status, and the decisions, conclusions and entries
        of people in its discussions filed after the sections were last edited.
        `brief=true` returns `state`, a short `task` header, `parent`, `features` and
        `transitions`; the sections that set the work come without it.

        `parent` is the one parent by key, title and status, `null` for a top-level task.
        `relations` counts the other links: `child_count`, `blocks`, `blocked_by` and
        `relates`, named by this task's role. `list_task_links` lists them one line each;
        the parent's goal, summary and decisions are in the parent's own `get_task`.

        Entries inside the answer, such as the summary and the remarks, carry their `refs`
        with the `title` of every target.

        The summary covers the case up to its own `no`; entries with a greater `no` are
        returned by `read_entries` with `after_no`. The index carries titles only, and
        entry bodies come from `read_entries`.

        A remark in `remarks` changes nothing in the task: it does not block
        `in_progress`, does not change the status and does not unlock the sections. It
        stays in `remarks` and in `open_remarks` until `resolve` gives it an outcome.

        `transitions` lists the targets of the transition table from the current status,
        not moves checked in advance: sections, summary, verdicts, blockers, unanswered
        questions, the `not_before` moment and children are checked by the `transition`
        call itself. Whether `in_progress` is open shows in the `blocked`, `deferred` and
        `open_blocking_questions` features; `deferred` stays true until the card's
        `not_before` passes, refusing entry with `task_deferred`.
        """
        async with runtime.call() as (session, actor):
            package = await tasks_service.read_task_package(session, key, actor=actor)
            if brief:
                return brief_package(package)  # type: ignore[return-value]
            return task_package(
                package,
                await case_service.entry_ref_titles(session, package_entries(package), actor=actor),
            )
