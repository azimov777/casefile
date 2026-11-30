"""Перечисления домена так, как их видит модель в `tools/list`.

Pydantic кладёт в схему перечисления докстроку класса. Докстроки перечислений домена —
документация разработчика на русском, и те же строки уезжают в `openapi.json` и дальше в
сгенерированный клиент интерфейса (`ui/src/shared/api/openapi.ts`). Метадата MCP при этом
английская (TRK-140#18), а править домен ради неё значило бы тащить правку через контракт
REST и клиент интерфейса.

Поэтому слой MCP объявляет свою схему каждого перечисления: `WithJsonSchema` заменяет
ссылку на `$defs` встроенной схемой со списком значений из самого перечисления и
английским описанием. Проверка значений остаётся доменной — меняется только схема.
Список значений собирается из перечисления, а не переписывается: новое значение домена
придёт в схему само.

У аргумента с собственным описанием (`Field(description=...)`) описание поля стоит в той
же встроенной схеме поверх описания перечисления — модель видит одно, более точное.
"""

from enum import StrEnum
from typing import Annotated

from pydantic import WithJsonSchema

from app.domain.area_links import AreaLinkKind
from app.domain.authors import AuthorKind
from app.domain.case import AnswerOutcome, EntryType, RemarkOutcome, TargetKind, VerdictOutcome
from app.domain.decisions import DecisionStatus
from app.domain.discussions import DiscussionStatus, DiscussionTurn
from app.domain.links import LinkKind
from app.domain.participants import ParticipantKind
from app.domain.tasks import TaskField, TaskPriority, TaskStatus


def described(enum: type[StrEnum], description: str) -> WithJsonSchema:
    """Встроенная схема перечисления: значения домена и английское описание."""
    return WithJsonSchema(
        {"type": "string", "enum": [member.value for member in enum], "description": description}
    )


TaskStatusSchema = Annotated[TaskStatus, described(TaskStatus, "Task status")]
TaskPrioritySchema = Annotated[
    TaskPriority, described(TaskPriority, "Task priority, from lowest to highest")
]
TaskFieldSchema = Annotated[TaskField, described(TaskField, "Task field")]
EntryTypeSchema = Annotated[
    EntryType,
    described(
        EntryType,
        "Case entry type. Types up to `note` are written by agents and humans; the types "
        "after it are filed by the tracker itself with the change they record",
    ),
]
EntryTargetKindSchema = Annotated[
    TargetKind, described(TargetKind, "What a case entry refers to by its type")
]
VerdictOutcomeSchema = Annotated[
    VerdictOutcome, described(VerdictOutcome, "Outcome of a review check")
]
RemarkOutcomeSchema = Annotated[
    RemarkOutcome, described(RemarkOutcome, "How a remark was resolved")
]
AnswerOutcomeSchema = Annotated[
    AnswerOutcome, described(AnswerOutcome, "How a question was closed by an answer")
]
DecisionStatusSchema = Annotated[
    DecisionStatus,
    described(
        DecisionStatus,
        "Status of a decision or finding of a project's or an area's case, computed on read: "
        "`superseded` once a later entry of the same type in the case names it in "
        "`supersedes`; a decision a human withdrew is `rejected` or `removed`, with no "
        "successor",
    ),
]
DiscussionStatusSchema = Annotated[DiscussionStatus, described(DiscussionStatus, "Status")]
DiscussionTurnSchema = Annotated[DiscussionTurn, described(DiscussionTurn, "Turn")]
LinkKindSchema = Annotated[
    LinkKind,
    described(LinkKind, "Link kind, named by the role of the task the link is shown for"),
]
AreaLinkKindSchema = Annotated[
    AreaLinkKind,
    described(
        AreaLinkKind,
        "Area link kind, named by the role of the area the entry is filed in: `see_also` "
        "in the source's case, `see_also_from` in the target's",
    ),
]


class LinkToolKind(StrEnum):
    """Вид в аргументе `link` и `unlink`: виды связи домена, привязка к обсуждению и связь
    областей `see_also`.

    Привязка задачи к обсуждению — не связь двух задач (`TRK#51`, п. 3), и в `LinkKind`
    её нет: там перечислены виды строк таблицы связей. Инструменты связи принимают её
    видом `attached` (решение TRK-671#11), связь областей — видом `see_also` (TRK-735):
    она ставится только по адресам областей. Поэтому у аргумента своё перечисление —
    виды домена, `attached` и `see_also`. Что виды домена здесь все и те же, стережёт
    проверка ниже.
    """

    PARENT = LinkKind.PARENT.value
    CHILD = LinkKind.CHILD.value
    BLOCKS = LinkKind.BLOCKS.value
    BLOCKED_BY = LinkKind.BLOCKED_BY.value
    RELATES = LinkKind.RELATES.value
    ATTACHED = EntryType.ATTACHED.value
    SEE_ALSO = AreaLinkKind.SEE_ALSO.value


assert {kind.value for kind in LinkToolKind} == {kind.value for kind in LinkKind} | {
    LinkToolKind.ATTACHED.value,
    AreaLinkKind.SEE_ALSO.value,
}, "виды связи домена и аргумента `link` разошлись"

LinkToolKindSchema = Annotated[
    LinkToolKind,
    described(
        LinkToolKind,
        "Link kind, named by the role of `key`; `attached` attaches a task to a discussion, "
        "`see_also` links areas",
    ),
]
AuthorKindSchema = Annotated[
    AuthorKind,
    described(
        AuthorKind,
        "Kind of author. `tracker` signs the service entries the tracker files itself",
    ),
]
ParticipantKindSchema = Annotated[
    ParticipantKind,
    described(
        ParticipantKind,
        "Kind of participant. It grants no rights: participants of either kind can make "
        "any entry and any transition",
    ),
]
