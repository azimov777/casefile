"""Блок `state` и краткий ответ `get_task(brief=true)` в формах MCP (TRK-579).

Блок считает домен (`app/domain/state.py`), здесь только форма. Скаляры те же, что у
`TaskStateRead` и `TaskBriefRead` в REST, а списки — числом (TRK-866): REST отдаёт их
интерфейсу целиком.

Описаний у полей почти нет намеренно: схема ответа едет в `tools/list` каждому агенту, и
каждая строка описания стоит токенов в каждом сеансе. Смысл полей сказан в описании
`get_task` и в TRK#153; имена говорят сами за себя. Статусы — строками, а не
перечислением: перечисление встало бы в схему копией у каждого поля.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.project_access import CLOSED_PROJECT_LABEL
from app.services.tasks import TaskPackage


def _without_titles(schema: dict[str, Any]) -> None:
    """Снимает из схемы модели заголовки полей: «After Summary» повторяет имя `after_summary`."""
    for prop in schema.get("properties", {}).values():
        prop.pop("title", None)


#: Общая настройка форм этого файла: схема без заголовков полей (токены в каждом сеансе).
COMPACT = ConfigDict(json_schema_extra=_without_titles)


class StateTransitionView(BaseModel):
    model_config = COMPACT

    no: int
    from_status: str | None
    to_status: str | None
    at: str
    by: str
    reason: str | None


class StateSummaryView(BaseModel):
    model_config = COMPACT

    no: int
    at: str
    next_step: str
    blockers: str
    unmeasured: str | None


class StateWarningView(BaseModel):
    model_config = COMPACT

    no: int
    by: str
    title: str


class TaskStateView(BaseModel):
    """Where the task stands now, computed on read from the case and the links."""

    model_config = COMPACT

    status: str
    last_transition: StateTransitionView | None
    last_summary: StateSummaryView | None
    after_summary: int | None
    recent: list[str] = Field(description="`#no type author time: title`, latest last")
    recent_total: int
    warning: StateWarningView | None
    blockers: int
    hidden_blockers: int
    children: dict[str, int]
    decisions_after_card: int
    discussions_after_card: int
    project_decisions_after_card: list[str]


def task_state(package: TaskPackage) -> TaskStateView:
    """Блок `state` в форме MCP (TRK-866): списки числом, перечисляют их методы.

    От `TaskStateRead` в REST блок расходится намеренно: REST отдаёт интерфейсу списки
    целиком, агенту они идут числом. Открытые вопросы и замечания считают `features`;
    названия читают `list_task_entries`, `list_discussions` и `list_task_links`, как сказано
    в описании `get_task`.
    """
    value = package.state
    return TaskStateView(
        status=value.status.value,
        last_transition=None
        if value.last_transition is None
        else StateTransitionView.model_validate(value.last_transition, from_attributes=True),
        last_summary=None
        if value.last_summary is None
        else StateSummaryView.model_validate(value.last_summary, from_attributes=True),
        after_summary=value.after_summary,
        recent=value.recent,
        recent_total=value.recent_total,
        warning=None
        if value.warning is None
        else StateWarningView(no=value.warning.no, by=value.warning.by, title=value.warning.title),
        blockers=len(value.blockers),
        hidden_blockers=sum(1 for item in value.blockers if item == CLOSED_PROJECT_LABEL),
        children=value.children,
        decisions_after_card=len(value.decisions_after_card),
        discussions_after_card=len(value.discussions_after_card),
        project_decisions_after_card=value.project_decisions_after_card,
    )


class TaskBriefCardView(BaseModel):
    """Card header in the short answer."""

    model_config = COMPACT

    key: str
    title: str
    status: str
    assignee: str | None
    priority: str
    area: str | None
    version: int
    updated_at: datetime
