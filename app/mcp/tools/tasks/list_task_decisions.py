"""Инструмент `list_task_decisions`: решения проекта и области, на которые опирается задача.

`get_task` называет их число (`decision_count`, TRK-866), а перечисляет их этот инструмент.
Решений у задачи не больше `MAX_DECISIONS` (20) в домене, и ответ при наибольших значениях
полей короче W (тест `tests/test_get_task_length.py`), поэтому страниц у метода нет
(TRK/mcp#85, раздел 4).
"""

from pydantic import BaseModel, Field

from app.mcp.arguments import TaskKeyArg
from app.mcp.enums import DecisionStatusSchema
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import decisions as decisions_service
from app.services import tasks as tasks_service
from app.services.decisions import CitedDecision


class DecisionSuccessorView(BaseModel):
    """The later decision that replaced this one."""

    ref: str = Field(description="Address of the `decision` entry: `TRK#15` or `TRK/mcp#3`")
    title: str


class TaskDecisionView(BaseModel):
    """Decision the task relies on, with its status computed on read."""

    ref: str = Field(
        description="Address of the `decision` entry in its project's or area's case",
        examples=["TRK#15"],
    )
    title: str
    status: DecisionStatusSchema
    superseded_by: DecisionSuccessorView | None = Field(
        description="The later decision that named this one in `supersedes`; `null` in force"
    )


class TaskDecisionsView(BaseModel):
    """Decisions the task relies on, in the order of its `decisions` field."""

    items: list[TaskDecisionView]


def task_decision(value: CitedDecision) -> TaskDecisionView:
    """Решение задачи: ссылка, название, статус и преемник ссылкой с названием."""
    return TaskDecisionView(
        ref=value.ref,
        title=value.title,
        status=value.status,
        superseded_by=None
        if value.superseded_by is None
        else DecisionSuccessorView(ref=value.superseded_by.ref, title=value.superseded_by.title),
    )


def register(tools: Toolset) -> None:
    """Объявляет `list_task_decisions`."""
    runtime = tools.runtime

    @tools.tool(title="List task decisions", annotations=READ_ONLY)
    async def list_task_decisions(key: TaskKeyArg) -> TaskDecisionsView:
        """Lists the project and area decisions one task relies on, in the order of its
        `decisions` field, at most 20: `ref`, `title`, `status` and, for a
        replaced decision, `superseded_by` with the successor's `ref` and `title`. All of
        them come in one answer, without pages.

        `get_task` counts them in `decision_count`. A decision's body is read with
        `read_project_entries(key="TRK", nos=[15])`, the key of an area is `TRK/mcp`.
        """
        async with runtime.call() as (session, actor):
            task = await tasks_service.read_task(session, key, actor=actor)
            cited = await decisions_service.cited_decisions(session, task.decisions, actor=actor)
            return TaskDecisionsView(items=[task_decision(item) for item in cited])
