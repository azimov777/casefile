"""Блок `state` и краткий ответ `get_task_brief` в формах MCP (TRK-579).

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

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer

from app.domain.project_access import CLOSED_PROJECT_LABEL
from app.domain.write_limits import (
    SUMMARY_BLOCKERS,
    SUMMARY_DONE,
    SUMMARY_NEXT_STEP,
    SUMMARY_REMAINING,
    SUMMARY_UNMEASURED,
)
from app.mcp.response_size import clip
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


class StateBase(BaseModel):
    """Where the task stands now, computed on read from the case and the links."""

    model_config = COMPACT

    status: str
    last_transition: StateTransitionView | None
    warning: StateWarningView | None
    blockers: int
    hidden_blockers: int
    children: dict[str, int]
    decisions_after_card: int
    discussions_after_card: int
    project_decisions_after_card: list[str]


class TaskStateView(StateBase):
    """Where the task stands now, in the short answer: the summary cut to its next step."""

    last_summary: StateSummaryView | None
    after_summary: int | None
    recent: list[str] = Field(description="`#no type author time: title`, latest last")
    recent_total: int


class StateFullSummaryView(BaseModel):
    """Latest summary of the case with every part, each cut at its limit H (TRK/mcp#89)."""

    model_config = COMPACT

    no: int
    at: str
    done: str
    remaining: str
    blockers: str
    next_step: str
    unmeasured: str | None
    cut: dict[str, int] | None = Field(
        default=None,
        description="Present only when a part is cut: its name and its full stored length",
    )

    @model_serializer(mode="wrap")
    def _cut_only_where_set(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Признак обрезки — только у сводки, где часть обрезана."""
        dumped: dict[str, Any] = handler(self)
        if dumped.get("cut") is None:
            dumped.pop("cut", None)
        return dumped


class PackageStateView(StateBase):
    """Where the task stands now, in the full answer: the one latest summary, whole."""

    last_summary: StateFullSummaryView | None


#: Предел H каждой части сводки (TRK/mcp#89): что длиннее — старая запись или текст человека —
#: приходит обрезанным, `cut` называет часть и её полную длину.
SUMMARY_PART_LIMITS: dict[str, int] = {
    "done": SUMMARY_DONE.hard,
    "remaining": SUMMARY_REMAINING.hard,
    "blockers": SUMMARY_BLOCKERS.hard,
    "next_step": SUMMARY_NEXT_STEP.hard,
    "unmeasured": SUMMARY_UNMEASURED.hard,
}


def full_summary(package: TaskPackage) -> StateFullSummaryView | None:
    """Последняя сводка со всеми частями: номер и время из блока `state`, части из нагрузки."""
    entry = package.summary
    shown = package.state.last_summary
    if entry is None or shown is None:
        return None
    payload = entry.payload
    parts: dict[str, str | None] = {}
    cut: dict[str, int] = {}
    for name, limit in SUMMARY_PART_LIMITS.items():
        value = payload.get(name)
        if not isinstance(value, str):
            parts[name] = None
            continue
        text, was_cut = clip(value, limit)
        parts[name] = text
        if was_cut:
            cut[name] = len(value)
    return StateFullSummaryView(
        no=shown.no,
        at=shown.at,
        done=parts["done"] or "",
        remaining=parts["remaining"] or "",
        blockers=parts["blockers"] or "",
        next_step=parts["next_step"] or "",
        unmeasured=parts["unmeasured"],
        cut=cut or None,
    )


def _state_fields(package: TaskPackage) -> dict[str, Any]:
    """Поля `state`, общие у полного и краткого ответа: списки числом (TRK-866)."""
    value = package.state
    return {
        "status": value.status.value,
        "last_transition": None
        if value.last_transition is None
        else StateTransitionView.model_validate(value.last_transition, from_attributes=True),
        "warning": None
        if value.warning is None
        else StateWarningView(no=value.warning.no, by=value.warning.by, title=value.warning.title),
        "blockers": len(value.blockers),
        "hidden_blockers": sum(1 for item in value.blockers if item == CLOSED_PROJECT_LABEL),
        "children": value.children,
        "decisions_after_card": len(value.decisions_after_card),
        "discussions_after_card": len(value.discussions_after_card),
        "project_decisions_after_card": value.project_decisions_after_card,
    }


def task_state(package: TaskPackage) -> TaskStateView:
    """Блок `state` краткого ответа (TRK-866): списки числом, перечисляют их методы.

    От `TaskStateRead` в REST блок расходится намеренно: REST отдаёт интерфейсу списки
    целиком, агенту они идут числом. Открытые вопросы и замечания считают `features`;
    названия читают `list_task_entries`, `list_discussions` и `list_task_links`.
    """
    value = package.state
    return TaskStateView(
        **_state_fields(package),
        last_summary=None
        if value.last_summary is None
        else StateSummaryView.model_validate(value.last_summary, from_attributes=True),
        after_summary=value.after_summary,
        recent=value.recent,
        recent_total=value.recent_total,
    )


def package_state(package: TaskPackage) -> PackageStateView:
    """Блок `state` полного ответа (TRK-807): сводка одна и целиком, без `recent` и
    `after_summary` — их смысл несут шапки последних записей и номер сводки."""
    return PackageStateView(**_state_fields(package), last_summary=full_summary(package))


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
