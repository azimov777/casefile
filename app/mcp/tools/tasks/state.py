"""Блок `state` и краткий ответ `get_task(brief=true)` в формах MCP (TRK-579).

Поле в поле те же, что `TaskStateRead` и `TaskBriefRead` в REST: агент и человек видят одно
состояние задачи. Блок считает домен (`app/domain/state.py`), здесь только форма.

Описаний у полей почти нет намеренно: схема ответа едет в `tools/list` каждому агенту, и
каждая строка описания стоит токенов в каждом сеансе. Смысл полей сказан в описании
`get_task` и в TRK#153; имена говорят сами за себя. Статусы — строками, а не
перечислением: перечисление встало бы в схему копией у каждого поля.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.links import LinkKind
from app.domain.project_access import CLOSED_PROJECT_LABEL
from app.domain.state import TITLE_LIMIT, clip
from app.domain.tasks import CLOSED_STATUSES
from app.services.tasks import TaskPackage


@dataclass(frozen=True, slots=True)
class PreviewLimits:
    """K каждого превью `get_task`: сколько элементов списка ответ несёт рядом с числом.

    Выведены неравенством TRK-857#14 при W = 38 000 и пределе текстов задачи 13 271
    (выкладка в деле TRK-866, тест `tests/test_get_task_length.py`): остаток после постоянной
    части 1 564 знака раздан в порядке обсуждения, вопросы, замечания, блокеры, записи после
    правки карточки. Поле с K = 0 — только число. При W = 35 000 постоянная часть уже
    больше предела и все K — нули.
    """

    discussions: int = 1
    questions: int = 3
    remarks: int = 2
    blockers: int = 1
    decisions_after_card: int = 1
    discussions_after_card: int = 1


PREVIEW = PreviewLimits()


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


class StateQuestionView(BaseModel):
    model_config = COMPACT

    no: int
    blocking: bool
    title: str
    discussion: str | None


class StateRemarkView(BaseModel):
    model_config = COMPACT

    no: int
    title: str


class StateWarningView(BaseModel):
    model_config = COMPACT

    no: int
    by: str
    title: str


class StateBlockerView(BaseModel):
    model_config = COMPACT

    key: str
    title: str


class StateEntryView(BaseModel):
    """Case entry of this task by number and title."""

    model_config = COMPACT

    no: int
    title: str


class StateDiscussionEntryView(BaseModel):
    """Entry of an attached discussion by its address `TRK~7#5` and title."""

    model_config = COMPACT

    ref: str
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
    questions: list[StateQuestionView]
    remarks: list[StateRemarkView]
    warning: StateWarningView | None
    blockers: list[StateBlockerView]
    blocker_total: int
    blockers_hidden: int
    children: dict[str, int]
    decisions_after_card: list[StateEntryView]
    decisions_after_card_total: int
    discussions_after_card: list[StateDiscussionEntryView]
    discussions_after_card_total: int
    project_decisions_after_card: list[str]


def _newest_first[T](items: Sequence[T]) -> list[T]:
    return list(reversed(items))


def task_state(package: TaskPackage) -> TaskStateView:
    """Блок `state` в форме MCP (TRK-866): списки — число и превью до K, новые первыми.

    От `TaskStateRead` в REST блок расходится намеренно: REST отдаёт интерфейсу списки целиком,
    агенту они идут числом (`features.open_questions`, `features.open_remarks`,
    `blocker_total`, `*_total`) и превью с названиями; список целиком читает метод,
    названный в описании `get_task`. K каждого превью — `PREVIEW`.
    """
    value = package.state
    titles = {heading.no: heading.title for heading in package.index}
    hidden = sum(1 for item in value.blockers if item == CLOSED_PROJECT_LABEL)
    blockers = sorted(
        (
            link
            for link in package.links
            if link.kind is LinkKind.BLOCKED_BY and link.other.status not in CLOSED_STATUSES
        ),
        key=lambda link: link.created_at,
        reverse=True,
    )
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
        questions=[
            StateQuestionView(
                no=item.no, blocking=item.blocking, title=item.title, discussion=item.discussion
            )
            for item in _newest_first(value.questions)[: PREVIEW.questions]
        ],
        remarks=[
            StateRemarkView(no=item.no, title=item.title)
            for item in _newest_first(value.remarks)[: PREVIEW.remarks]
        ],
        warning=None
        if value.warning is None
        else StateWarningView(no=value.warning.no, by=value.warning.by, title=value.warning.title),
        blockers=[
            StateBlockerView(key=link.other.key, title=clip(link.other.title, TITLE_LIMIT))
            for link in blockers[: PREVIEW.blockers]
        ],
        blocker_total=len(value.blockers),
        blockers_hidden=hidden,
        children=value.children,
        decisions_after_card=[
            StateEntryView(no=no, title=clip(titles.get(no, ""), TITLE_LIMIT))
            for no in _newest_first(value.decisions_after_card)[: PREVIEW.decisions_after_card]
        ],
        decisions_after_card_total=len(value.decisions_after_card),
        discussions_after_card=[
            StateDiscussionEntryView(ref=ref, title=clip(title, TITLE_LIMIT))
            for ref, title in _newest_first(
                list(
                    zip(
                        value.discussions_after_card,
                        package.discussions_after_card_titles,
                        strict=True,
                    )
                )
            )[: PREVIEW.discussions_after_card]
        ],
        discussions_after_card_total=len(value.discussions_after_card),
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
