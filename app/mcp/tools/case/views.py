"""Формы записи дела: запись целиком, строка описи с фактами, короткий ответ подшивки.

Отдают их инструменты дела, `get_task` (сводка, вопросы, замечания, опись), `close_task`
(записи закрытия) и `wait_journal`. Почему ответ подшивки короче записи — в шапке
`app/mcp/views.py`.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, JsonValue, SerializerFunctionWrapHandler, model_serializer

from app.db.models.entry import Entry
from app.domain.case import (
    REF_TITLE_LIMIT,
    AnswerFacts,
    AssigneeChangedFacts,
    AttachmentFacts,
    AttributeFacts,
    EntryFacts,
    EntryHeading,
    EntryTarget,
    EntryType,
    FieldChangedFacts,
    LinkFacts,
    MovedFacts,
    NoFacts,
    QuestionFacts,
    ResolutionFacts,
    SectionChangedFacts,
    StatusChangedFacts,
    VerdictFacts,
    WarningFacts,
    format_entry_ref,
    read_payload,
)
from app.domain.files import FileCard
from app.domain.write_limits import OverLimit
from app.mcp.enums import (
    AnswerOutcomeSchema,
    AreaLinkKindSchema,
    DecisionStatusSchema,
    EntryTargetKindSchema,
    EntryTypeSchema,
    LinkKindSchema,
    RemarkOutcomeSchema,
    TaskFieldSchema,
    TaskStatusSchema,
    VerdictOutcomeSchema,
)
from app.mcp.views import (
    AttachedFileView,
    AuthorView,
    OverLimitMarked,
    attached_file,
    author,
    over_limit_views,
)
from app.services.decisions import Standing


class NoFactsView(BaseModel):
    """No facts: the author writes the entry title."""

    type: Literal[
        EntryType.SUMMARY,
        EntryType.DECISION,
        EntryType.ATTEMPT,
        EntryType.FINDING,
        EntryType.ARTIFACT,
        EntryType.REMARK,
        EntryType.ACCEPTANCE,
        EntryType.CONCLUSION,
        EntryType.NOTE,
        EntryType.CREATED,
        EntryType.CLOSED,
        EntryType.ARCHIVED,
        EntryType.RESTORED,
        EntryType.DECISION_REVIEW,
    ]


class StatusChangedFactsView(BaseModel):
    """Status change: both ends and whether a reason was given."""

    type: Literal[EntryType.STATUS_CHANGED]
    from_status: TaskStatusSchema | None
    to_status: TaskStatusSchema | None
    has_reason: bool | None


class SectionChangedFactsView(BaseModel):
    """Section change: which field, and which check for a single-check edit."""

    type: Literal[EntryType.SECTION_CHANGED]
    field: TaskFieldSchema | None
    check_no: int | None


class FieldChangedFactsView(BaseModel):
    """Change of a non-section field: which one."""

    type: Literal[EntryType.FIELD_CHANGED]
    field: TaskFieldSchema | None


class AssigneeChangedFactsView(BaseModel):
    """Assignee change: both names."""

    type: Literal[EntryType.ASSIGNEE_CHANGED]
    assignee_from: str | None
    assignee_to: str | None


class LinkFactsView(BaseModel):
    """Link added or removed: its kind and the other side."""

    type: Literal[EntryType.LINK_ADDED, EntryType.LINK_REMOVED]
    link_kind: LinkKindSchema | AreaLinkKindSchema | None
    other_key: str | None
    other_area: str | None = None


class QuestionFactsView(BaseModel):
    """Question: addressees and whether it blocks the work."""

    type: Literal[EntryType.QUESTION]
    addressees: list[str] | None
    blocking: bool | None
    options: list[str] | None = None


class AnswerFactsView(BaseModel):
    """Answer: the question of the same task it closes, how, and what replaced it."""

    type: Literal[EntryType.ANSWER]
    question_no: int | None
    outcome: AnswerOutcomeSchema | None
    replaced_by: int | None
    relayed_from: str | None = None
    choice: str | None = None


class VerdictFactsView(BaseModel):
    """Verdict: which check, its outcome and whether the check was rewritten since."""

    type: Literal[EntryType.VERDICT]
    check_no: int | None
    outcome: VerdictOutcomeSchema | None
    outdated: bool | None


class ResolutionFactsView(BaseModel):
    """Resolution: which remark, its outcome and the continuation task."""

    type: Literal[EntryType.RESOLUTION]
    remark_no: int | None
    outcome: RemarkOutcomeSchema | None
    continuation_key: str | None


class AttributeFactsView(BaseModel):
    """Project attribute created, changed or removed: its name."""

    type: Literal[
        EntryType.ATTRIBUTE_CREATED, EntryType.ATTRIBUTE_CHANGED, EntryType.ATTRIBUTE_REMOVED
    ]
    name: str | None


class MovedFactsView(BaseModel):
    """Task moved to another project: the key it left and the key it got."""

    type: Literal[EntryType.MOVED]
    from_key: str | None
    to_key: str | None


class WarningFactsView(BaseModel):
    """Warning: numbers of the checks closed `partial` and `unverifiable`."""

    type: Literal[EntryType.WARNING]
    partial: list[int] | None
    unverifiable: list[int] | None


class AttachmentFactsView(BaseModel):
    """Task attached to a discussion or detached from it: both sides."""

    type: Literal[EntryType.ATTACHED, EntryType.DETACHED]
    task_key: str | None
    discussion: str | None


type FactsView = Annotated[
    NoFactsView
    | StatusChangedFactsView
    | SectionChangedFactsView
    | FieldChangedFactsView
    | AssigneeChangedFactsView
    | LinkFactsView
    | QuestionFactsView
    | AnswerFactsView
    | VerdictFactsView
    | ResolutionFactsView
    | AttributeFactsView
    | MovedFactsView
    | WarningFactsView
    | AttachmentFactsView,
    Field(discriminator="type"),
]
"""Факты записи: те же формы и те же поля в том же порядке, что в схеме REST."""


def facts(value: EntryFacts) -> FactsView:
    """Факты записи для описи: те же формы и поля, что в схеме REST.

    Пакет преемника обязан совпадать с ответом REST поле в поле (обзорная проверка
    задачи 03, `tests/test_mcp_tools.py`), поэтому «отдать факты только интерфейсу»
    нельзя: расхождение здесь означало бы два разных описания одного дела. Разметка по
    `type` едет и сюда — по ней агент видит состав полей своей записи в `outputSchema`
    инструмента, до вызова, а не по тому, какие ключи пришли непустыми.

    Разбор — по форме факта, а не по типу записи: форм меньше, чем типов, и
    сопоставление одного с другим живёт в одном месте, в домене (`FACTS_BY_ENTRY_TYPE`).
    """
    match value:
        case NoFacts():
            return NoFactsView(type=value.type)
        case StatusChangedFacts():
            return StatusChangedFactsView(
                type=value.type,
                from_status=value.from_status,
                to_status=value.to_status,
                has_reason=value.has_reason,
            )
        case SectionChangedFacts():
            return SectionChangedFactsView(
                type=value.type, field=value.field, check_no=value.check_no
            )
        case FieldChangedFacts():
            return FieldChangedFactsView(type=value.type, field=value.field)
        case AssigneeChangedFacts():
            return AssigneeChangedFactsView(
                type=value.type,
                assignee_from=value.assignee_from,
                assignee_to=value.assignee_to,
            )
        case LinkFacts():
            return LinkFactsView(
                type=value.type,
                link_kind=value.link_kind,
                other_key=value.other_key,
                other_area=value.other_area,
            )
        case QuestionFacts():
            return QuestionFactsView(
                type=value.type,
                addressees=None if value.addressees is None else list(value.addressees),
                blocking=value.blocking,
                options=None if value.options is None else list(value.options),
            )
        case AnswerFacts():
            return AnswerFactsView(
                type=value.type,
                question_no=value.question_no,
                outcome=value.outcome,
                replaced_by=value.replaced_by,
                relayed_from=value.relayed_from,
                choice=value.choice,
            )
        case VerdictFacts():
            return VerdictFactsView(
                type=value.type,
                check_no=value.check_no,
                outcome=value.outcome,
                outdated=value.outdated,
            )
        case ResolutionFacts():
            return ResolutionFactsView(
                type=value.type,
                remark_no=value.remark_no,
                outcome=value.outcome,
                continuation_key=value.continuation_key,
            )
        case AttributeFacts():
            return AttributeFactsView(type=value.type, name=value.name)
        case MovedFacts():
            return MovedFactsView(type=value.type, from_key=value.from_key, to_key=value.to_key)
        case WarningFacts():
            return WarningFactsView(
                type=value.type,
                partial=None if value.partial is None else list(value.partial),
                unverifiable=None if value.unverifiable is None else list(value.unverifiable),
            )
        case AttachmentFacts():
            return AttachmentFactsView(
                type=value.type, task_key=value.task_key, discussion=value.discussion
            )
    # Форма фактов, заведённая в домене без представления здесь, — дефект объединения, а
    # не рабочее состояние: молча вернуть `None` значило бы отдать агенту опись без строки.
    raise TypeError(f"форма фактов без представления MCP: {type(value).__name__}")


class HeadingView(BaseModel):
    """Line of the case index: what is known of an entry without its body."""

    no: int
    type: EntryTypeSchema
    author: AuthorView
    created_at: datetime
    title: str
    action_id: str | None = Field(
        default=None,
        description=(
            "Marks the single call that filed this entry: entries of one call share "
            "the same value, entries of another call never do. `null` on entries "
            "filed before this field existed"
        ),
    )
    facts: FactsView


def heading(value: EntryHeading) -> HeadingView:
    """Строка описи дела: то, что видно о записи, не читая её тела."""
    return HeadingView(
        no=value.no,
        type=value.type,
        author=author(value.author),
        created_at=value.created_at,
        title=value.title,
        action_id=None if value.action_id is None else str(value.action_id),
        facts=facts(value.facts),
    )


class EntryTargetView(BaseModel):
    """What an entry refers to by its type; the other task or discussion comes with its title."""

    kind: EntryTargetKindSchema
    no: int | None = Field(
        default=None, description="Number of the check, remark or question in this task's case"
    )
    key: str | None = Field(
        default=None, description="Key of the other task or address of the discussion"
    )
    title: str | None = Field(
        default=None, description="Title of that task or discussion; `null` when it is not shown"
    )
    outdated: bool | None = Field(
        default=None,
        description=(
            "Only on a verdict, and only `true`: its check was rewritten after the verdict was "
            "filed, so the verdict speaks of the earlier wording"
        ),
    )

    @model_serializer(mode="wrap")
    def _outdated_only_when_true(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Ключ `outdated` — только у вердикта с переписанной проверкой."""
        dumped: dict[str, Any] = handler(self)
        if not self.outdated:
            dumped.pop("outdated", None)
        return dumped


class EntryRowView(BaseModel):
    """Line of the case list: an entry without its body and what it refers to."""

    no: int
    type: EntryTypeSchema
    author: AuthorView
    created_at: datetime
    title: str
    target: EntryTargetView | None = Field(
        description=(
            "What the entry refers to: a verdict its check, a resolution its remark, an "
            "answer its question, a link the other task, an attach or detach the "
            "discussion; `null` for other types"
        )
    )


def entry_target(value: EntryTarget | None) -> EntryTargetView | None:
    """Цель записи для строки описи. Название вида «на что ссылается» несёт `title`:
    сюда же встаёт название у ссылок записи (TRK-868)."""
    if value is None:
        return None
    return EntryTargetView(
        kind=value.kind,
        no=value.no,
        key=value.key,
        title=value.title,
        outdated=True if value.outdated else None,
    )


def entry_row(value: EntryHeading, target: EntryTarget | None) -> EntryRowView:
    """Строка описи страницами: без `facts` и `action_id`, с целью записи."""
    return EntryRowView(
        no=value.no,
        type=value.type,
        author=author(value.author),
        created_at=value.created_at,
        title=value.title,
        target=entry_target(target),
    )


class OwnedEntryRowView(EntryRowView):
    """Line of a project's or area's case list: the line of a task's case plus the address
    of the entry and, on a decision or finding, its standing."""

    ref: str = Field(
        description="Address of the entry, as `TRK#7` in a project or `TRK/mcp#7` in an area"
    )
    status: DecisionStatusSchema | None = Field(
        default=None,
        description=(
            "Present only on a `decision` or `finding`: `in_force`, `superseded` once a later "
            "entry of the same type names this one in `supersedes`, `rejected` or `removed` on "
            "a decision a human withdrew"
        ),
    )
    superseded_by: int | None = Field(
        default=None,
        description=(
            "Present together with `status`: number of the entry that superseded this one, "
            "the direct successor rather than the end of a chain; `null` while in force and "
            "on a `rejected` or `removed` decision"
        ),
    )

    # Как у `EntryView`: статуса у записи другого типа нет, и два ключа были бы `null` в
    # каждой строке описи.
    @model_serializer(mode="wrap")
    def _standing_only_where_it_has_meaning(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """Убирает `status` и `superseded_by`, когда статуса у записи нет."""
        dumped: dict[str, Any] = handler(self)
        if self.status is None:
            dumped.pop("status", None)
            dumped.pop("superseded_by", None)
        return dumped


def owned_entry_row(
    owner: str, value: EntryHeading, target: EntryTarget | None, standing: Standing | None
) -> OwnedEntryRowView:
    """Строка описи дела проекта или области: строка описи задачи, адрес записи и статус."""
    row = entry_row(value, target)
    return OwnedEntryRowView(
        **row.model_dump(),
        ref=format_entry_ref(owner, value.no),
        status=None if standing is None else standing.status,
        superseded_by=None if standing is None else standing.superseded_by,
    )


# Запись дела целиком.
#
# `payload` — единственное поле слоя без объявленной формы, и это то же исключение,
# что и в схеме REST (`TRK/api#61`, «`payload` записи дела — исключение из
# типизации, названное по месту»): нагрузка своя у каждого типа записи, и типизирует
# её отдельная задача — сразу в обоих интерфейсах, иначе они разойдутся. `JsonValue`,
# а не `Any`: форма свободна, но значение обязано быть представимо в JSON.
class RefView(BaseModel):
    """A reference of an entry and what it points at."""

    ref: str = Field(
        description=(
            "The reference as filed: a task `TRK-42`, an entry of a task `TRK-42#12`, of a "
            "project `TRK#7`, of an area `TRK/mcp#3` or of a discussion `TRK~7#3`, a "
            "discussion `TRK~7`, or a URL"
        )
    )
    title: str | None = Field(
        default=None,
        description=(
            "Title of the task, entry or discussion the reference points at, cut to "
            f"{REF_TITLE_LIMIT} characters with `…` at the end. Absent on a URL, on a target "
            "that does not exist, and on a target in a project closed to the caller"
        ),
    )
    title_length: int | None = Field(
        default=None,
        description="Full length of the title; present only when `title` is cut",
    )

    @model_serializer(mode="wrap")
    def _named_only_where_it_is_known(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """Убирает `title` и `title_length`, когда названия нет или оно целое."""
        dumped: dict[str, Any] = handler(self)
        if self.title is None:
            dumped.pop("title", None)
        if self.title_length is None:
            dumped.pop("title_length", None)
        return dumped


def ref_view(ref: str, titles: Mapping[str, str] | None) -> RefView:
    """Ссылка с названием цели из `titles`; длинное название режется с «…» и называет длину."""
    title = None if titles is None else titles.get(ref)
    if title is None:
        return RefView(ref=ref)
    if len(title) <= REF_TITLE_LIMIT:
        return RefView(ref=ref, title=title)
    return RefView(
        ref=ref, title=title[: REF_TITLE_LIMIT - 1].rstrip() + "…", title_length=len(title)
    )


class EntryView(BaseModel):
    """Case entry in full."""

    id: str
    seq: int = Field(description="Journal sequence number, usable as `after` of `wait_journal`")
    no: int
    task_key: str | None = Field(
        description="Key of the owning task; `null` for an entry of a project's or area's case"
    )
    project_key: str | None = Field(
        description=(
            "Key of the owning project for an entry of a project's case (`TRK#7`); `null` otherwise"
        )
    )
    area: str | None = Field(
        default=None,
        description="Address of the owning area (`TRK/promotion#3`); `null` otherwise",
    )
    discussion: str | None = Field(
        default=None,
        description="Address of the owning discussion (`TRK~7#3`); `null` otherwise",
    )
    type: EntryTypeSchema
    author: AuthorView
    title: str
    body: str
    payload: dict[str, JsonValue]
    refs: list[RefView]
    created_at: datetime
    action_id: str | None = Field(
        default=None,
        description=(
            "Marks the single call that filed this entry: entries of one call share "
            "the same value, entries of another call never do. `null` on entries "
            "filed before this field existed"
        ),
    )
    status: DecisionStatusSchema | None = Field(
        default=None,
        description=(
            "Present only on a `decision` or `finding` of a project's or an area's case read "
            "by `read_project_entries`: `superseded` once a later entry of the same type in "
            "the case names this one in `supersedes`, `rejected` or `removed` on a decision a "
            "human withdrew, `in_force` until then. Absent on "
            "other types, in a task's case and in `wait_journal`"
        ),
    )
    superseded_by: int | None = Field(
        default=None,
        description=(
            "Present together with `status`: number of the entry in the same case that "
            "superseded this one, the direct successor rather than the end of a chain; "
            "`null` while in force and on a `rejected` or `removed` decision"
        ),
    )
    files: list[AttachedFileView] | None = Field(
        default=None,
        description="Present only on an entry that attaches files, in order",
    )
    lifted_by: list[RefView] | None = Field(
        default=None,
        description=(
            "Present only on a draft (a `decision` or `finding` of a task's case filed "
            "with `draft_for`) returned by `read_entries`: the entries of the named project's "
            "or area's case that reference the draft in `refs`, as `TRK/mcp#5` with its "
            "title; empty while it is not lifted. Absent on other entries and in `wait_journal`"
        ),
    )

    # Статус записи есть только у решений и заметок дела проекта или области; у остальных
    # записей два ключа были бы `null` в каждой строке `read_entries`, `get_task`,
    # `wait_journal`, то есть шумом в контексте агента (TRK-665). Ключи уходят вместе, по
    # `status`: у действующей записи `superseded_by: null` значим. Подъём — по тому же
    # правилу: только у черновика, где пустой список значим («не поднят»). Схему
    # сериализатор не портит (см. `FoundTaskView`): поля необязательны, и `outputSchema`
    # это показывает.
    @model_serializer(mode="wrap")
    def _standing_only_where_it_has_meaning(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """Убирает `status` и `superseded_by`, когда статуса у записи нет, и `lifted_by`,
        когда запись не черновик."""
        return self._prune(handler(self))

    def _prune(self, dumped: dict[str, Any]) -> dict[str, Any]:
        """Правило сериализатора; наследник добавляет к нему своё и повторяет сериализатор."""
        if self.status is None:
            dumped.pop("status", None)
            dumped.pop("superseded_by", None)
        if self.lifted_by is None:
            dumped.pop("lifted_by", None)
        if not self.files:
            dumped.pop("files", None)
        return dumped


def entry(
    value: Entry,
    *,
    task_key: str | None = None,
    project_key: str | None = None,
    area: str | None = None,
    discussion: str | None = None,
    standing: Standing | None = None,
    lifted_by: Sequence[str] | None = None,
    titles: Mapping[str, str] | None = None,
    files: Sequence[FileCard] | None = None,
) -> EntryView:
    """Запись дела целиком. Ключ владельца приходит извне: у записи только `task_id`,
    `project_id`, `area_id` или `discussion_id`. Передаётся ровно один — как и в REST
    (`entry_read`).
    Нагрузка читается тем же правилом, что и в REST, — `read_payload`: ответ, подшитый до
    исходов, приходит с `outcome: answered`, а не без ключа. `standing` — статус решения
    или заметки, посчитанный чтением дела проекта или области; без него `status` и
    `superseded_by` в ответе MCP нет вовсе (в REST — `null`). `lifted_by` — подъёмы
    черновика, посчитанные чтением дела задачи; без него поля в ответе MCP нет. `files` —
    карточки вложений записи (`files_service.entry_attachments`); у записи без вложений поля нет.
    `titles` — названия целей ссылок (`case_service.ref_titles`): ссылка без названия в них
    остаётся голой."""
    owners = [key for key in (task_key, project_key, area, discussion) if key is not None]
    assert len(owners) == 1, "entry owner is exactly one key"
    return EntryView(
        id=str(value.id),
        seq=value.seq,
        no=value.no,
        task_key=task_key,
        project_key=project_key,
        area=area,
        discussion=discussion,
        type=value.type,
        author=author(value.author),
        title=value.title,
        body=value.body,
        payload=read_payload(value.type, value.payload),
        refs=[ref_view(ref, titles) for ref in value.refs],
        created_at=value.created_at,
        action_id=None if value.action_id is None else str(value.action_id),
        status=None if standing is None else standing.status,
        superseded_by=None if standing is None else standing.superseded_by,
        lifted_by=None if lifted_by is None else [ref_view(ref, titles) for ref in lifted_by],
        files=None if not files else [attached_file(card) for card in files],
    )


# Ответ подшивающего инструмента: чем запись адресуют, без самой записи.
#
# `title` — заголовок записи таким, каким он лёг в дело: и собранный трекером у сводки,
# ответа, вердикта и резолюции (`app/domain/case.py`, `TITLED_ENTRY_TYPES`), и присланный
# агентом. Тип поля остался `str | None`: ответ, сохранённый до этой правки, в ключах
# идемпотентности несёт `null`, и повтор обязан его поднять (`TRK/mcp#21`).
class AppendedEntryView(OverLimitMarked):
    """A filed entry, by its address rather than its content; the entry in full is
    returned by `read_entries`.
    """

    no: int = Field(
        description="Entry number in the task's case; with the key it forms `TRK-42#12`"
    )
    seq: int = Field(description="Journal sequence number, usable as `after` of `wait_journal`")
    task_key: str
    author: AuthorView
    title: str | None = Field(
        description=(
            "The title of the entry as filed: the one the caller sent, or the one the "
            "tracker built for entry types whose title is not sent (summary, answer, "
            "verdict, resolution, service entries)"
        )
    )
    created_at: datetime


def appended_entry(
    value: Entry, *, task_key: str, over_limit: Iterable[OverLimit] = ()
) -> AppendedEntryView:
    """Ответ подшивающего инструмента: чем запись адресуют, без самой записи.

    Почему не запись целиком — в шапке `app/mcp/views.py`. Заголовок — всегда заголовок
    записи в деле: присланный или собранный трекером.
    """
    return AppendedEntryView(
        no=value.no,
        seq=value.seq,
        task_key=task_key,
        author=author(value.author),
        title=value.title,
        created_at=value.created_at,
        over_limit=over_limit_views(over_limit),
    )


# Ответ `ask`, `answer` и `add_conclusion`: адрес записи в деле обсуждения, а у ответа на
# прежний вопрос дела задачи — в деле задачи (решение `TRK#51`, п. 6). Поля владельца
# необязательны и с умолчанием: ответ `answer` до обсуждений сохранён в ключах
# идемпотентности без `discussion`, и повтор вчерашнего вызова обязан подняться этой же
# моделью (`TRK/mcp#21`, «Сузить форму ответа создающего инструмента можно,
# расширить — нельзя»).
class AppendedDiscussionEntryView(OverLimitMarked):
    """A filed question, answer or conclusion, by its address rather than its content;
    the entry in full is returned by `read_project_entries` for a discussion and by
    `read_entries` for a task.
    """

    no: int = Field(description="Entry number in the case of `discussion` or `task_key`")
    seq: int = Field(description="Journal sequence number, usable as `after` of `wait_journal`")
    discussion: str | None = None
    task_key: str | None = None
    author: AuthorView
    title: str | None = Field(
        description="The title of the entry as filed: the one sent, or the one the tracker built"
    )
    created_at: datetime
    attached_task: str | None = Field(
        default=None,
        description=(
            "Key of the task attached to the opened discussion; `null` unless `ask` was "
            "called with a task key"
        ),
    )


def appended_discussion_entry(
    value: Entry,
    *,
    discussion: str | None = None,
    task_key: str | None = None,
    attached_task: str | None = None,
    over_limit: Iterable[OverLimit] = (),
) -> AppendedDiscussionEntryView:
    """Ответ подшивки в дело обсуждения — или в дело задачи у ответа на прежний вопрос.
    Владелец — ровно один, как у `entry`. `attached_task` — ключ задачи, которую `ask`
    привязал к обсуждению; поле `task_key` его не заменяет: оно называет владельца записи."""
    assert (discussion is None) != (task_key is None), "entry owner is exactly one key"
    return AppendedDiscussionEntryView(
        no=value.no,
        seq=value.seq,
        discussion=discussion,
        task_key=task_key,
        author=author(value.author),
        title=value.title,
        created_at=value.created_at,
        attached_task=attached_task,
        over_limit=over_limit_views(over_limit),
    )


# Ответ `add_project_entry`: то же, что у записи задачи, но адрес — ключ проекта или адрес
# области (TRK#57), и заголовка нет вовсе: у всех типов записи проекта его
# присылает сам агент (`app/domain/case.py`, `PROJECT_ENTRY_TYPES`), и поле всегда было бы
# `null`. Поле адреса осталось `project_key` — форма ответа создающего инструмента живёт
# сутки в ключах идемпотентности, и переименование уронило бы повтор вчерашнего вызова.
class AppendedProjectEntryView(OverLimitMarked):
    """A filed project, area or discussion case entry, by its address rather than its content;
    the entry in full is returned by `read_project_entries`.
    """

    no: int = Field(
        description=(
            "Entry number in the case; with the key it forms `TRK#7`, `TRK/promotion#3` "
            "or `TRK~7#3`"
        )
    )
    seq: int = Field(description="Journal sequence number, usable as `after` of `wait_journal`")
    project_key: str = Field(
        description="Project key, area address or discussion address of the case"
    )
    author: AuthorView
    created_at: datetime


def appended_project_entry(
    value: Entry, *, project_key: str, over_limit: Iterable[OverLimit] = ()
) -> AppendedProjectEntryView:
    """Ответ `add_project_entry`: адрес записи в деле проекта, без самой записи."""
    return AppendedProjectEntryView(
        no=value.no,
        seq=value.seq,
        project_key=project_key,
        author=author(value.author),
        created_at=value.created_at,
        over_limit=over_limit_views(over_limit),
    )
