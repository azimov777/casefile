"""Сценарии по задачам: создать, прочитать, частично обновить, перевести статус.

## Единая точка мутаций

Всё, что меняет задачу, проходит через `apply_task_changes`. Она принимает «что
меняем» (`TaskChanges` и, если это переход, `Transition`), «кто меняет» (`Actor`) и
возвращает список **фактических** изменений — поле, было, стало. К этой точке
подключены проверка прав, оптимистичная блокировка, правила «что можно править в этом
статусе», проверки перехода и служебные записи дела. Мутация, сделанная мимо неё, не
попадёт в дело — и обнаружится это как пропавшая страница, далеко от места ошибки.

«Фактических» — не формальность. Поле, переданное со значением, равным текущему,
записи не даёт и версию не поднимает: иначе дело заполнилось бы страницами «раздел
изменён с A на A».

## Что не передано и что передано как null

Признак «не передано» — общий на проект (`app/core/sentinels.py`). У задачи это не
украшение: исполнитель очищается именно передачей `null`, и склеить «очистить» с «не
трогать» значило бы либо не дать снять исполнителя, либо затирать его при каждом
частичном обновлении.

## Оптимистичная блокировка

У задачи есть `version`. Клиент присылает ту, которую видел; расхождение — `409
version_conflict`. Проверка двойная: сравнение в Python до записи даёт понятные
подробности, а `version_id_col` у модели ловит гонку, которая случилась между чтением
и `UPDATE`. Отсутствие версии в запросе — не согласие на перезапись, а режим для
вызовов, где гонки нет: инструмент MCP, работающий с только что прочитанной задачей.

## Версии мало: факты перехода лежат вне задачи

Блокеры и дети — чужие строки, и их появление `version` задачи не двигает. Поэтому
мутирующий сценарий первым делом занимает очередь изменений (`app/db/locks.py`) и
перечитывает под ней задачу: пока он держит очередь, соседняя транзакция не поставит
связь и не родит ребёнка между чтением фактов и фиксацией.

Транзакцию функции не фиксируют: границу держит вход в приложение.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from app.core.errors import AppError
from app.core.sentinels import UNSET, is_set
from app.db.models.area import Area
from app.db.models.author import created_by_columns
from app.db.models.entry import Entry
from app.db.models.project import Project
from app.db.models.task import Task
from app.db.pagination import Page, decode_cursor, encode_cursor
from app.db.project_scope import require_open
from app.db.repositories import DiscussionRepository, EntryRepository, TaskRepository
from app.domain import state as state_domain
from app.domain.case import EntryHeading, is_blocking_question
from app.domain.errors import (
    AreaProjectMismatchError,
    AreaRequiredError,
    TaskAlreadyInProjectError,
    TaskChecksFrozenError,
    TaskClosedError,
    TaskFieldLockedError,
    TaskFieldsInvalidError,
    TaskNotFoundError,
    TaskVersionConflictError,
)
from app.domain.links import LinkKind
from app.domain.project_access import CLOSED_PROJECT_LABEL, is_open
from app.domain.tasks import (
    BACKLOG_ONLY_FIELDS,
    CHECK_EDIT_FIELD,
    DECISIONS_ADD_FIELD,
    DECISIONS_REMOVE_FIELD,
    DEFAULT_PRIORITY,
    FIRST_CHECK_NUMBER,
    INITIAL_STATUS,
    REPLACE_FIELD,
    CheckEdit,
    CheckGap,
    TaskFeatures,
    TaskField,
    TaskPriority,
    TaskStatus,
    TextReplace,
    TransitionFacts,
    allowed_transitions,
    apply_check_edit,
    apply_decision_edit,
    apply_text_replace,
    editable_fields,
    ensure_transition_allowed,
    format_task_key,
    is_closed,
    moment_text,
    moved_previous_keys,
    normalize_fields,
    normalize_reason,
    normalize_task_key,
    parse_status,
    require_move_keys,
    require_move_reason,
    returning_key,
    section_values,
)
from app.services import areas as areas_service
from app.services import case as case_service
from app.services import closed_refs, freeze
from app.services import decisions as decisions_service
from app.services import discussions as discussions_service
from app.services import links as links_service
from app.services import projects as projects_service
from app.services.auth import Actor


@dataclass(frozen=True, slots=True)
class TaskChanges:
    """Что меняем в задаче. Не переданное поле остаётся `UNSET` и не трогается.

    `assignee` объявлен как `str | None`: `null` осмыслен и снимает исполнителя.
    У остальных полей `null` смысла не имеет, и передавать его нельзя.

    Статуса здесь нет: он меняется только переходом (`Transition`), у которого свои
    проверки и своя запись в деле.
    """

    title: str = UNSET
    description: str = UNSET
    goal: str = UNSET
    context: str = UNSET
    constraints: str = UNSET
    output: str = UNSET
    checks: Sequence[str] = UNSET
    check: CheckEdit = UNSET
    assignee: str | None = UNSET
    priority: TaskPriority | str = UNSET
    #: Адрес области проекта задачи; `None` снимает область.
    area: str | None = UNSET
    #: Момент «не раньше»: строка ISO 8601 со смещением пояса или готовый `datetime`;
    #: `None` снимает момент.
    not_before: str | datetime | None = UNSET
    decisions: Sequence[str] = UNSET
    #: Точечные правки текста и ссылок: к полю задачи приводятся в `apply_task_changes`,
    #: под очередью изменений, по нынешнему значению.
    replace: TextReplace = UNSET
    decisions_add: Sequence[str] = UNSET
    decisions_remove: Sequence[str] = UNSET

    #: Поля, у которых нет одноимённого поля задачи: они разбираются отдельно.
    _NOT_TASK_FIELDS = frozenset({"check", "replace", "decisions_add", "decisions_remove"})

    def given(self) -> dict[TaskField, Any]:
        """Только переданные поля, по именам домена. Точечной правки здесь нет."""
        return {
            TaskField(item.name): getattr(self, item.name)
            for item in fields(self)
            if item.name not in self._NOT_TASK_FIELDS and is_set(getattr(self, item.name))
        }


@dataclass(frozen=True, slots=True)
class Transition:
    """Куда перевести задачу и почему. `to` — строка из MCP или член перечисления из REST."""

    to: TaskStatus | str
    reason: str | None = None
    #: Ход пришёл из закрытия (`close_task`), а не из перевода статуса. Только с этим
    #: признаком домен пропускает переход в `done`; значение по умолчанию его запрещает,
    #: поэтому вторая дверь в `done` не открывается по забывчивости.
    closing: bool = False


@dataclass(frozen=True, slots=True)
class TaskChange:
    """Одно фактическое изменение: какое поле, что было, что стало — уже в JSON-виде.

    `check_no` заполнен у точечной правки проверки, и тогда `before` и `after` — тексты
    самой проверки, а не всего списка. Номер уезжает в служебную запись: «раздел
    `checks` изменён» не говорит читающему, какой вердикт после этого перестал
    относиться к делу.
    """

    field: str
    before: Any
    after: Any
    check_no: int | None = None


@dataclass(frozen=True, slots=True)
class TaskMutation:
    """Результат применения изменений: сама задача, что реально изменилось и чем это подшито.

    Пустой список — законный результат: клиент прислал то, что уже стоит. Версия при
    этом не растёт, дело не пополняется, и повторный запрос с той же версией не упрётся
    в конфликт.

    `entries` — номера служебных записей, подшитых **этим** вызовом, в порядке полей из
    `changes`: на каждое изменение приходится ровно одна запись, и списки идут парой.
    Номера нужны короткому ответу MCP (`app/mcp/tools/tasks/views.py`, `mutation`): без них
    агент, получивший короткий ответ, не сможет сослаться на только что подшитую запись и
    пойдёт за ней вторым вызовом — то есть ровно за тем, что короткий ответ экономил.
    REST их не показывает: интерфейс перечитывает карточку целиком.
    """

    task: Task
    changes: tuple[TaskChange, ...] = ()
    entries: tuple[int, ...] = ()

    @property
    def changed(self) -> bool:
        return bool(self.changes)


@dataclass(frozen=True, slots=True)
class TaskClosure:
    """Результат закрытия: задача и всё, что подшил этот вызов, в порядке подшивки.

    Записи целиком, а не номера, как у `TaskMutation`: короткий ответ закрытия называет
    каждую подшитую запись тем же составом, каким её называет подшивающий инструмент
    (`no`, `seq`, автор, время, выведенный заголовок), и собрать это из номеров было бы
    нечем. Список кончается записью `status_changed`: закрытие — тоже страница дела.
    """

    task: Task
    entries: tuple[Entry, ...]


@dataclass(frozen=True, slots=True)
class TaskPackage:
    """Всё, что нужно агенту с чистым контекстом, одним вызовом (TRK#153).

    Полно хранится, по оглавлению читается: карточка, связи, вычисляемые признаки,
    последняя сводка, открытые вопросы и неразобранные замечания приезжают **целиком**,
    а остальные записи — строками описи. Тела читаются точечно (`list_entries`,
    `read_entry`).

    Инструмент MCP `get_task` (задача 28) отдаёт эту же структуру.
    """

    task: Task
    #: Состояние на момент чтения: считается из того, что пакет читает и так, и не хранится
    #: (TRK#154; TRK-579).
    state: state_domain.TaskState
    #: Родитель и дети — отдельными полями, а не видами в `links` (TRK-135): в связи вид
    #: назван ролью **своей** задачи, и `{kind: parent, other: X}` читали как «родитель —
    #: X». Имя поля отвечает на вопрос «кто родитель» без разбора области.
    parent: links_service.TaskLink | None
    children: list[links_service.TaskLink]
    #: Остальные связи — `blocks`, `blocked_by`, `relates`; `parent`/`child` здесь нет.
    links: list[links_service.TaskLink]
    #: Решения проекта, на которые опирается задача, со статусом, посчитанным при чтении
    #: (TRK#156). Полем пакета, как родитель: карточка несёт только то, что
    #: хранится в строке задачи, а статус решения — чужое состояние.
    decisions: list[decisions_service.CitedDecision]
    features: TaskFeatures
    summary: Entry | None
    questions: list[Entry]
    #: Замечания без резолюции целиком: «вышло не то» обязано попасться на глаза
    #: читателю с любым контекстом, а не лежать строкой описи (TRK#135).
    remarks: list[Entry]
    #: Обсуждения, к которым задача привязана, — открытые и закрытые, с чьим ходом,
    #: открытыми вопросами и последним итогом (решение `TRK#51`, п. 5): работу задают и
    #: они, а вопрос обсуждения держит вход в работу.
    discussions: list[discussions_service.TaskDiscussion]
    transitions: tuple[TaskStatus, ...]
    index: list[EntryHeading]
    #: Заголовки записей `state.discussions_after_card`, по одному на ссылку и в том же порядке
    #: (TRK-866): блок хранит только ссылки, а названия нужны превью MCP. Закрытый проект назван
    #: той же меткой, что и его ссылка.
    discussions_after_card_titles: list[str]


# --- Чтение ---------------------------------------------------------------------------


async def get_task(session: AsyncSession, key: str) -> Task:
    """Задача по ключу или `task_not_found`. Адресация мягкая: `trk-1` находит `TRK-1`.

    Ключ разбирается доменом, а не сравнивается строкой: `TRK-007` и `TRK-1-2` — не
    ключи задач, и молча искать по ним нечего. Задача закрытого агенту проекта —
    `project_not_allowed` (TRK~28#6); других прав не проверяет: точка входа интерфейса —
    `read_task`.
    """
    canonical = normalize_task_key(key)
    task = await TaskRepository(session).get_by_key(canonical)
    if task is None:
        raise TaskNotFoundError(details={"key": canonical})
    require_open(session, task.project)
    return task


async def read_task(session: AsyncSession, key: str, *, actor: Actor) -> Task:
    return await get_task(session, key)


async def read_task_links(
    session: AsyncSession,
    key: str,
    *,
    actor: Actor,
    limit: int,
    cursor: str | None = None,
) -> Page[links_service.TaskLink]:
    """Страница связей задачи с обеих сторон, каждая под именем со стороны этой задачи (TRK-859).

    Тот же набор, что в пакете: связь с задачей закрытого агенту проекта не показывается
    (TRK~28#6). Порядок — `(created_at, id)` строки связи, как отдаёт `list_links`: он
    не меняется между чтениями, и обход страниц не теряет и не повторяет строки даже при
    равном времени. Курсор — позиция последней отданной строки; связь, снятая между
    страницами, обход не ломает: берётся всё, что стоит после позиции.
    """
    task = await read_task(session, key, actor=actor)
    links = await links_service.list_links(session, task, actor=actor)
    shown = [link for link in links if is_open(actor.project_access, link.other.project_id)]
    if cursor is not None:
        after = decode_cursor(cursor)
        shown = [link for link in shown if (link.created_at, link.id) > after]
    rest = shown[limit:]
    shown = shown[:limit]
    return Page(
        items=shown,
        next_cursor=encode_cursor(shown[-1].created_at, shown[-1].id) if rest else None,
    )


async def read_task_package(session: AsyncSession, key: str, *, actor: Actor) -> TaskPackage:
    """Собирает пакет преемника: карточка, связи, признаки, сводка, вопросы, опись, переходы.

    Признаки не хранятся, а считаются из уже прочитанного: связи, список открытых
    вопросов, последняя сводка и опись нужны пакету целиком, а `blocked`, счётчики,
    `last_summary_at` и `last_entry_at` — это их производные. Отдельный запрос стоит один
    признак — `deferred`: ему нужны часы базы, и считает его то же выражение, что проверку
    входа в `in_progress` и отбор `deferred:`. Второй — `open_drafts`: подъём черновика
    лежит в деле адресата, которого пакет не читает, и считает его запрос отбора
    `open_drafts:`.
    """
    task = await read_task(session, key, actor=actor)
    all_links = await links_service.list_links(session, task, actor=actor)
    # Связь с задачей закрытого агенту проекта не показывается: ни ключа, ни названия
    # (TRK~28#6). Признак `blocked` считается по всем связям: блокер, которого агент не
    # видит, задачу всё равно держит.
    links = [link for link in all_links if is_open(actor.project_access, link.other.project_id)]
    # Блокер закрытого проекта виден фактом без имени: `blocked` не остаётся без причины.
    hidden_blockers = [
        CLOSED_PROJECT_LABEL
        for link in all_links
        if link not in links
        and link.kind is LinkKind.BLOCKED_BY
        and not is_closed(link.other.status)
    ]
    hierarchy = links_service.split_hierarchy(links)
    summary = await case_service.last_summary(session, task, actor=actor)
    questions = await case_service.open_questions(session, task, actor=actor)
    discussion_questions = await case_service.open_discussion_questions(session, task, actor=actor)
    after_card = await case_service.discussion_entries_after_card(session, task, actor=actor)
    closed_keys = await closed_refs.closed_keys(session, actor.project_access)
    after_card_refs = closed_refs.mask_addresses([ref for ref, _ in after_card], closed_keys)
    remarks = await case_service.open_remarks(session, task, actor=actor)
    # Опись читается до признаков: `last_entry_at` считается из неё, и отдельного
    # запроса ради признака здесь по-прежнему нет ни одного.
    index = await case_service.case_index(session, task, actor=actor)
    decisions = await decisions_service.cited_decisions(session, task.decisions, actor=actor)
    last_change = await case_service.last_status_change(session, task, actor=actor)
    deferred = await TaskRepository(session).is_deferred(task.not_before)
    discussions = await discussions_service.task_discussions(
        session, task, actor=actor, open_questions=discussion_questions
    )
    return TaskPackage(
        task=task,
        state=_task_state(
            task,
            index=index,
            last_change=last_change,
            summary=summary,
            questions=questions,
            discussion_questions=await closed_refs.mask_discussion_questions(
                session, discussion_questions, actor.project_access
            ),
            remarks=remarks,
            links=links,
            hidden_blockers=hidden_blockers,
            children=hierarchy.children,
            discussions_after_card=after_card_refs,
            project_decisions_after_card=await decisions_service.project_decisions_after_card(
                session, task, actor=actor
            ),
        ),
        parent=hierarchy.parent,
        children=hierarchy.children,
        links=hierarchy.others,
        decisions=decisions,
        features=case_service.features(
            questions,
            summary,
            index,
            blocked=links_service.blocked(all_links),
            deferred=deferred,
            discussion_questions=[question for question, _ in discussion_questions],
            open_drafts=await case_service.count_open_drafts(session, task),
            remarks=remarks,
        ),
        summary=summary,
        questions=questions,
        remarks=remarks,
        discussions=discussions,
        transitions=allowed_transitions(task.status),
        index=index,
        discussions_after_card_titles=[
            CLOSED_PROJECT_LABEL if shown == CLOSED_PROJECT_LABEL else title
            for shown, (_, title) in zip(after_card_refs, after_card, strict=True)
        ],
    )


def _task_state(
    task: Task,
    *,
    index: Sequence[EntryHeading],
    last_change: Entry | None,
    summary: Entry | None,
    questions: Sequence[Entry],
    discussion_questions: Sequence[tuple[Entry, str]],
    remarks: Sequence[Entry],
    links: Sequence[links_service.TaskLink],
    hidden_blockers: Sequence[str],
    children: Sequence[links_service.TaskLink],
    discussions_after_card: Sequence[str],
    project_decisions_after_card: Sequence[str],
) -> state_domain.TaskState:
    """Блок `state` из прочитанного пакетом: записи и связи переводятся во входы домена.

    Вопросы — сначала прежние вопросы дела задачи, потом вопросы её незакрытых обсуждений
    с адресом обсуждения: те же, что считает признак `open_blocking_questions` и что
    называет отказ входа в работу."""
    return state_domain.build_state(
        status=task.status,
        index=index,
        last_change=None
        if last_change is None
        else state_domain.status_change(
            no=last_change.no,
            author=last_change.author,
            created_at=last_change.created_at,
            payload=last_change.payload,
        ),
        summary=None
        if summary is None
        else state_domain.SummaryParts(
            no=summary.no,
            created_at=summary.created_at,
            next_step=str(summary.payload.get("next_step", "")),
            blockers=str(summary.payload.get("blockers", "")),
            unmeasured=(
                str(summary.payload["unmeasured"])
                if summary.payload.get("unmeasured") is not None
                else None
            ),
        ),
        questions=[
            state_domain.OpenQuestion(
                no=question.no,
                addressees=list(question.payload.get("addressees") or []),
                blocking=is_blocking_question(question.payload),
                title=question.title,
            )
            for question in questions
        ]
        + [
            state_domain.OpenQuestion(
                no=question.no,
                addressees=list(question.payload.get("addressees") or []),
                blocking=is_blocking_question(question.payload),
                title=question.title,
                discussion=address,
            )
            for question, address in discussion_questions
        ],
        remarks=[
            state_domain.OpenRemark(no=remark.no, author=remark.author, title=remark.title)
            for remark in remarks
        ],
        open_blockers=[
            link.other.key
            for link in links
            if link.kind is LinkKind.BLOCKED_BY and not is_closed(link.other.status)
        ]
        + list(hidden_blockers),
        children=[
            state_domain.ChildStatus(key=link.other.key, status=link.other.status)
            for link in children
        ],
        discussions_after_card=discussions_after_card,
        project_decisions_after_card=project_decisions_after_card,
    )


# --- Создание -------------------------------------------------------------------------


async def create_task(
    session: AsyncSession,
    *,
    actor: Actor,
    project: Project,
    title: str,
    description: str,
    goal: str = "",
    context: str = "",
    constraints: str = "",
    output: str = "",
    checks: Sequence[str] = (),
    assignee: str | None = None,
    priority: TaskPriority | str = DEFAULT_PRIORITY,
    decisions: Sequence[str] = (),
    area: str | None = None,
    not_before: str | datetime | None = None,
) -> Task:
    """Заводит задачу в `backlog`. Статус не принимается: новая задача рождается только там.

    Порядок шагов важен: сначала проверяется всё, что может отказать, и только потом
    выдаётся номер. Номер выдаётся атомарным `UPDATE ... RETURNING` и при откате
    транзакции теряется навсегда (`TRK/db#18`), а неудачные запросы у агентов —
    обычное дело. Новую проверку ставить **до** выдачи номера.

    Очередь изменений занимается раньше строки проекта: единый порядок захвата
    (`app/db/locks.py`) — то, чем два одновременных создания не встают друг о друга.
    """
    # Заморозка архива — до номера, как и всякая проверка создания.
    await freeze.lock_unfrozen(session, project=project)

    stored = normalize_fields(
        {
            TaskField.TITLE: title,
            TaskField.DESCRIPTION: description,
            TaskField.GOAL: goal,
            TaskField.CONTEXT: context,
            TaskField.CONSTRAINTS: constraints,
            TaskField.OUTPUT: output,
            TaskField.CHECKS: checks,
            TaskField.ASSIGNEE: assignee,
            TaskField.PRIORITY: priority,
            TaskField.AREA: area,
            TaskField.NOT_BEFORE: not_before,
            TaskField.DECISIONS: decisions,
        }
    )
    # Область ищется и проверяется до номера, как решения: отказ не сжигает ключ.
    # Области родителя ребёнок не берёт: у `create_task` её не берут ни из чего,
    # кроме этого аргумента (TRK#57).
    resolved_area = await _resolve_required_area(
        session, project=project, address=stored.pop(TaskField.AREA), actor=actor
    )
    # Решения проекта — проверка с базой, но тоже до номера: отказ не сжигает ключ.
    await decisions_service.check_cited(session, before=(), after=stored[TaskField.DECISIONS])

    # Номер — последним, после всех проверок: см. строку документации выше.
    number = await projects_service.next_task_number(session, project, actor=actor)

    # Проект передаётся объектом, а не идентификатором: у только что созданной задачи
    # связь иначе не загружена, и сборка ответа полезла бы за ней в базу вне
    # async-контекста — падение `MissingGreenlet` далеко от места ошибки.
    task = Task(
        key=format_task_key(project.key, number),
        project=project,
        area=resolved_area,
        status=INITIAL_STATUS,
        version=1,
        **{field.value: value for field, value in stored.items()},
        **created_by_columns(actor.author),
    )
    await TaskRepository(session).add(task)
    # Первая страница дела — в той же транзакции: откат уносит обе разом, и ленты
    # никогда не увидит задачу, которой не появилось.
    action_id = uuid.uuid4()
    await case_service.record_created(session, task, actor=actor, action_id=action_id)
    if task.not_before is not None:
        # Момент — носитель ожидания (решение проекта `TRK#47`), а у остальных носителей
        # запись в деле есть всегда: вопрос сам запись, `blocked_by` подшивает
        # `link_added`. Задача, рождённая отложенной, без этой строки ждала бы молча —
        # дело не называло бы ни момента, ни того, кто его поставил. Одно действие с
        # `created`: это один вызов.
        await case_service.record_field_changed(
            session,
            task,
            actor=actor,
            field=TaskField.NOT_BEFORE,
            before=None,
            after=moment_text(task.not_before),
            action_id=action_id,
        )
    return task


# --- Изменение ------------------------------------------------------------------------


async def update_task(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    changes: TaskChanges,
    expected_version: int | None = None,
) -> TaskMutation:
    """Частичное обновление: применяются только переданные поля.

    Ключ и статус в изменения не входят: ключ меняется переносом (`move_task`), статус — переходом.
    """
    return await apply_task_changes(
        session,
        task,
        actor=actor,
        changes=changes,
        expected_version=expected_version,
        action="task.update",
    )


async def transition_task(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    to: TaskStatus | str,
    reason: str | None = None,
    expected_version: int | None = None,
) -> TaskMutation:
    """Переводит задачу по таблице переходов с проверками из домена."""
    return await apply_task_changes(
        session,
        task,
        actor=actor,
        changes=TaskChanges(),
        transition=Transition(to=to, reason=reason),
        expected_version=expected_version,
        action="task.transition",
    )


async def close_task(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    summary: case_service.SummaryFiling,
    verdicts: Sequence[case_service.VerdictFiling] = (),
    entries: Sequence[case_service.EntryFiling] = (),
    expected_version: int | None = None,
) -> TaskClosure:
    """Подшивает присланное и переводит задачу в `done` — одной транзакцией.

    Единственная дверь в `done`: перевод статуса отдельным ходом домен отклоняет
    (`check_done_is_reached_by_closing`). Транзакция здесь не своя — её держит вход
    приложения, — и именно поэтому закрытие либо случается целиком, либо не оставляет
    следа: отказ на любой записи, на любом вердикте или на самом переходе откатывает
    всё вместе, включая занятый ключ идемпотентности.

    Порядок подшивки — записи, вердикты, предупреждение, сводка — задаёт не удобство, а
    дисциплина (TRK#189): сводка идёт последней, потому что она пересказывает
    исход проверок, а не план. Требования выхода при этом никто не подменяет: их считает
    та же проверка перехода, и считает **после** подшивки, поэтому вердикты этого вызова
    в неё попадают наравне с подшитыми раньше по ходу работы. Задача, у которой проверка
    осталась без вердикта или с `failed`, не закроется и с полным пакетом.

    Предупреждение (`warning`) подшивается, только если последний вердикт этого захода
    по какой-то проверке — `partial` или `unverifiable` (решение TRK-561#11). Аргумента
    для него нет: его вызывает исход, который выбрал исполнитель, а не отдельная воля.

    Очередь изменений занимается первой, до подшивки: под ней задача перечитывается, и
    дальше и номера записей, и факты перехода относятся к одному моменту.

    Всё, что здесь подшито, — одно действие (TRK-118): записи, вердикты, сводка и
    финальный `status_changed` несут один `action_id`, сгенерированный один раз, до
    первой подшивки, и переданный явно в каждую — как в `apply_task_changes`, так и в
    записи выше него.
    """
    await freeze.lock_unfrozen(session, task)
    _ensure_version(task, expected_version)
    action_id = uuid.uuid4()

    filed: list[Entry] = []
    for item in entries:
        filed.append(
            await case_service.add_entry(
                session,
                task,
                actor=actor,
                type=item.type,
                title=item.title,
                body=item.body,
                refs=item.refs,
                draft_for=item.draft_for,
                action_id=action_id,
            )
        )
    for verdict in verdicts:
        filed.append(
            await case_service.add_verdict(
                session,
                task,
                actor=actor,
                check_no=verdict.check_no,
                outcome=verdict.outcome,
                evidence=verdict.evidence,
                action_id=action_id,
            )
        )
    # Предупреждение — после вердиктов, потому что считается по ним, включая подшитые
    # раньше по ходу работы, и до сводки, которая пересказывает исход закрытия. Отказ
    # перехода ниже откатывает и его: предупреждение без закрытия не остаётся.
    incomplete = await case_service.incomplete_checks(session, task)
    if incomplete:
        filed.append(
            await case_service.record_warning(
                session, task, actor=actor, checks=incomplete, action_id=action_id
            )
        )
    filed.append(
        await case_service.add_summary(
            session,
            task,
            actor=actor,
            done=summary.done,
            remaining=summary.remaining,
            blockers=summary.blockers,
            next_step=summary.next_step,
            unmeasured=summary.unmeasured,
            closing=True,
            action_id=action_id,
        )
    )

    mutation = await apply_task_changes(
        session,
        task,
        actor=actor,
        changes=TaskChanges(),
        transition=Transition(to=TaskStatus.DONE, closing=True),
        expected_version=expected_version,
        action="task.close",
        action_id=action_id,
    )
    # Запись о переходе подшил переход, и наружу он отдаёт её номер, а не саму запись.
    # Дочитывается она здесь, одним запросом по адресу «задача и номер»: ответ закрытия
    # называет **всё**, что подшилось, и пропуск последней страницы читался бы как дыра
    # в нумерации.
    for no in mutation.entries:
        filed.append(await case_service.read_entry(session, task, no, actor=actor))
    return TaskClosure(task=task, entries=tuple(filed))


@dataclass(frozen=True, slots=True)
class TaskMove:
    """Результат переноса: задача с новым ключом и подшитая запись `moved`."""

    task: Task
    entry: Entry


async def move_task(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    project: Project,
    reason: str | None,
    area: str | None = None,
    expected_version: int | None = None,
) -> TaskMove:
    """Переносит задачу в другой проект: новый ключ, прежний — в `previous_keys`, запись `moved`.

    Правила — TRK#113: набор `main`, причина
    обязательна, целевой проект другой, ни один из двух не в архиве; статус задачи не
    важен — закрытая переносится тоже, и это единственное изменение закрытой задачи сверх
    записей в дело. Меняются только проект, ключ и прежние ключи: связи, родство и дело
    держатся не на ключах.

    Ключ в целевом проекте — прежний, если он там уже был (`returning_key`), иначе
    следующий номер счётчика. Номер берётся **последним**, после всех проверок: как у
    создания задачи, откат уносит выданный номер навсегда (`TRK/db#20`).

    Область целевого проекта обязательна (`area_required`): прежняя остаётся в старом
    проекте, и без новой перенос рождал бы в проекте задачу без области в обход правила.
    Область ищется и проверяется до номера, как и всё, что может отказать.

    Одновременные переносы одной задачи идут по одному: очередь изменений занимается
    первым шагом, и под ней задача перечитывается (`lock_unfrozen`). Второй перенос
    видит задачу уже на новом месте — и в тот же проект отвечает
    `task_already_in_project`, а с прочитанной раньше `version` — `version_conflict`.
    """
    checked = require_move_reason(reason, key=task.key)
    await freeze.lock_unfrozen(session, task, project=project)
    _ensure_version(task, expected_version)
    if task.project_id == project.id:
        raise TaskAlreadyInProjectError(details={"key": task.key, "project": project.key})

    normalized_area = normalize_fields({TaskField.AREA: area})[TaskField.AREA]
    new_area = await _resolve_required_area(
        session, project=project, address=normalized_area, actor=actor
    )

    from_key = task.key
    from_project = task.project.key
    to_key = returning_key(task.previous_keys, to_project=project.key)
    if to_key is None:
        number = await projects_service.next_task_number(session, project, actor=actor)
        to_key = format_task_key(project.key, number)

    task.previous_keys = moved_previous_keys(from_key, task.previous_keys, to_key=to_key)
    task.key = to_key
    task.project = project
    # Область принадлежит проекту: прежняя снимается, область целевого проекта ставится
    # тем же действием (TRK#110). Архив прежней области переносу не мешает.
    dropped_area = None if task.area is None else task.area.address
    task.area = new_area
    await _flush_checking_version(session, task, expected_version)
    entry = await case_service.record_moved(
        session,
        task,
        actor=actor,
        from_project=from_project,
        to_project=project.key,
        from_key=from_key,
        to_key=to_key,
        reason=checked,
    )
    await case_service.record_field_changed(
        session,
        task,
        actor=actor,
        field=TaskField.AREA,
        before=dropped_area,
        after=new_area.address,
    )
    return TaskMove(task=task, entry=entry)


# Итог пакетного переноса по одному элементу списка (TRK-309) — три формы, а не одна с
# необязательными полями: у каждого исхода свои поля, и тип говорит, какие есть. `key` —
# элемент списка как прислан: по нему звавший сверяет итог со своим списком. Значения, а
# не объекты ORM: откат точки сохранения следующей задачи мог бы устареть объект задачи,
# перенесённой раньше, и ответ читал бы его мимо `await`.
@dataclass(frozen=True, slots=True)
class TaskMoved:
    """Задача перенесена: ключи до и после и номер записи `moved`."""

    key: str
    from_key: str
    to_key: str
    no: int


@dataclass(frozen=True, slots=True)
class TaskAlreadyThere:
    """Задача уже лежит в целевом проекте под ключом `to_key` (`task_already_in_project`)."""

    key: str
    to_key: str


@dataclass(frozen=True, slots=True)
class TaskMoveRefused:
    """Отказ по этой задаче: доменная ошибка с кодом, сообщением и подробностями."""

    key: str
    refusal: AppError


type TaskMoveOutcome = TaskMoved | TaskAlreadyThere | TaskMoveRefused


async def move_tasks(
    session: AsyncSession,
    keys: Sequence[str],
    *,
    actor: Actor,
    project_key: str,
    reason: str | None,
    area: str | None = None,
) -> tuple[TaskMoveOutcome, ...]:
    """Переносит задачи списка в один проект по одной, в порядке списка; итог — по каждой.

    Решение владельца (TRK-309#2): не «всё или ничего», а каждая задача сама по себе.
    Отказы, общие для всего списка, отвечают целиком и до первого переноса: набор
    `main`, причина, размер списка (`require_move_keys`), неизвестный и архивный
    целевой проект — итог по каждой задаче повторял бы один и тот же отказ сотню раз.
    Остальное — своё у каждой задачи и уходит в её итог: неизвестный ключ, задача уже
    в целевом проекте, архивный исходный проект.

    Каждая задача переносится в своей точке сохранения (`begin_nested`): отказ одной
    откатывает только её правки, перенесённые до неё остаются в транзакции. Ловится
    только `AppError` — доменный отказ с кодом. Непредвиденная ошибка роняет вызов
    целиком, и граница транзакции откатывает весь пакет: ответ «перенесено» за
    незафиксированный перенос не отдаётся никогда.

    Очередь изменений занимается до первой задачи и держится до коммита, как у любого
    сценария; пакет, таким образом, — одна транзакция, и потолок размера списка стоит
    ради неё (`MAX_MOVE_KEYS`).
    """
    checked = require_move_reason(reason, key=None)
    listed = require_move_keys(keys)
    project = await projects_service.get_project(session, project_key)
    await freeze.lock_unfrozen(session, project=project)

    outcomes: list[TaskMoveOutcome] = []
    for key in listed:
        try:
            async with session.begin_nested():
                task = await get_task(session, key)
                moved = await move_task(
                    session, task, actor=actor, project=project, reason=checked, area=area
                )
        except TaskAlreadyInProjectError as refusal:
            outcomes.append(TaskAlreadyThere(key=key, to_key=refusal.details["key"]))
        except AppError as refusal:
            outcomes.append(TaskMoveRefused(key=key, refusal=refusal))
        else:
            outcomes.append(
                TaskMoved(
                    key=key,
                    from_key=moved.entry.payload["from_key"],
                    to_key=moved.task.key,
                    no=moved.entry.no,
                )
            )
            continue
        # Откат точки сохранения устаревает объекты, тронутые в ней, а ленивой догрузки в
        # асинхронной сессии нет: следующий перенос читал бы атрибуты проекта мимо
        # `await` и падал. Перечитывание возвращает проект в карту объектов свежим.
        await session.refresh(project)
    return tuple(outcomes)


async def apply_task_changes(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    changes: TaskChanges,
    transition: Transition | None = None,
    expected_version: int | None = None,
    action: str = "task.update",
    action_id: uuid.UUID | None = None,
) -> TaskMutation:
    """Единая точка изменения задачи. Возвращает список фактических изменений.

    Порядок шагов: права, очередь изменений, версия, право менять эти поля в этом
    статусе, форма значений, применение полей, переход, запись в базу с проверкой
    версии, служебные записи. Переход проверяется **после** применения полей, чтобы
    проверки видели будущее состояние разделов, если правка и переход однажды придут
    одним вызовом.

    Очередь изменений — вторым шагом, до всех проверок: задача приезжает сюда
    прочитанной роутером или инструментом, то есть снимком **до** блокировки. Под
    очередью она перечитывается, и дальше и версия, и статус, и факты перехода
    относятся к одному и тому же моменту, в котором больше никто не пишет.

    `action_id` — признак одного действия (TRK-118): все служебные записи, поданные
    этим вызовом (хоть семь `section_changed` разом), несут одно значение. `update_task`
    и `transition_task` вызывают эту функцию без него — тогда она генерирует своё,
    потому что сама и есть то единственное действие. `close_task` передаёт своё: у
    финального `status_changed` тот же `action_id`, что у записей, вердиктов и сводки,
    поданных им до перехода.
    """
    await freeze.lock_unfrozen(session, task)
    _ensure_version(task, expected_version)

    given = changes.given()
    edit = changes.check if is_set(changes.check) else None
    if edit is not None:
        # Список и точечная правка в одном вызове — это два ответа на вопрос «каким
        # стал раздел», и выбрать между ними трекеру нечем.
        if TaskField.CHECKS in given:
            raise TaskFieldsInvalidError(
                details={
                    "fields": [
                        {"field": CHECK_EDIT_FIELD, "reason": "conflicts_with", "other": "checks"}
                    ]
                }
            )
        # Номер проверяется по нынешнему списку задачи — значит, **под очередью**, где
        # список уже перечитан и больше никем не меняется.
        given[TaskField.CHECKS] = apply_check_edit(task.checks, edit)
    if is_set(changes.replace):
        replace = changes.replace
        if replace.field in given:
            raise TaskFieldsInvalidError(
                details={
                    "fields": [
                        {
                            "field": REPLACE_FIELD,
                            "reason": "conflicts_with",
                            "other": replace.field.value,
                        }
                    ]
                }
            )
        # Право править поле — по факту запроса, до разбора фрагмента: в `open` ответ
        # «поле закрыто», а не «фрагмента нет».
        _ensure_editable(task, {replace.field: replace.new})
        given[replace.field] = apply_text_replace(getattr(task, replace.field.value), replace)
    if is_set(changes.decisions_add) or is_set(changes.decisions_remove):
        if TaskField.DECISIONS in given:
            conflicting = [
                name
                for name, value in (
                    (DECISIONS_ADD_FIELD, changes.decisions_add),
                    (DECISIONS_REMOVE_FIELD, changes.decisions_remove),
                )
                if is_set(value)
            ]
            raise TaskFieldsInvalidError(
                details={
                    "fields": [
                        {"field": name, "reason": "conflicts_with", "other": "decisions"}
                        for name in conflicting
                    ]
                }
            )
        _ensure_editable(task, {TaskField.DECISIONS: None})
        given[TaskField.DECISIONS] = apply_decision_edit(
            task.decisions,
            add=changes.decisions_add if is_set(changes.decisions_add) else (),
            remove=changes.decisions_remove if is_set(changes.decisions_remove) else (),
        )
    if given:
        _ensure_editable(task, given)
        if TaskField.CHECKS in given:
            entered = await EntryRepository(session).first_entry_into_status(
                task.id, TaskStatus.IN_PROGRESS
            )
            if entered is not None:
                raise TaskChecksFrozenError(
                    details={"key": task.key, "first_in_progress_entry": entered}
                )
    normalized = normalize_fields(given)
    if TaskField.DECISIONS in normalized:
        # Под очередью: «решение ещё действует» читается в том же моменте, что и
        # фиксация. Проверяются только новые ссылки — стоявшие остаются и после замены
        # решения (TRK#108).
        await decisions_service.check_cited(
            session,
            before=task.decisions,
            after=normalized[TaskField.DECISIONS],
            key=task.key,
        )
    new_area: Area | None = None
    if TaskField.AREA in normalized:
        if normalized[TaskField.AREA] is None:
            # Область можно сменить, но не снять: иначе обязательность обходилась бы
            # сразу после создания.
            raise await _area_required(session, project=task.project, actor=actor, key=task.key)
        # Под очередью: существование, проект и архив области читаются в том же
        # моменте, что и фиксация. Уже стоящая область не проверяется заново — снять
        # её и оставить можно и в архиве.
        new_area = await _resolve_area(
            session,
            project=task.project,
            address=normalized[TaskField.AREA],
            current=task.area,
        )
    recorded: list[TaskChange] = []
    for field, after in normalized.items():
        if field is TaskField.AREA:
            before = None if task.area is None else task.area.address
            after = None if new_area is None else new_area.address
        else:
            before = getattr(task, field.value)
        if _same(before, after):
            continue
        recorded.append(_change(field, before, after, edit))
        if field is TaskField.AREA:
            task.area = new_area
            continue
        # JSONB-колонку нельзя менять на месте: SQLAlchemy не отслеживает мутации внутри
        # значения. `normalize_fields` всегда отдаёт новый список, поэтому присваивание
        # безопасно и для `checks`.
        setattr(task, field.value, after)

    status_change: tuple[TaskStatus, TaskStatus, str | None] | None = None
    if transition is not None:
        to_status = parse_status(transition.to)
        reason = normalize_reason(transition.reason)
        ensure_transition_allowed(
            await _transition_facts(
                session,
                task,
                to_status,
                reason,
                requester=actor.author.signature,
                closing=transition.closing,
            )
        )
        status_change = (task.status, to_status, reason)
        recorded.append(
            TaskChange(
                field=TaskField.STATUS.value, before=task.status.value, after=to_status.value
            )
        )
        task.status = to_status

    if not recorded:
        # Нечего записывать — значит, нечего и подшивать: клиент прислал то, что уже
        # стоит. Версия не растёт, дело не пополняется.
        return TaskMutation(task=task)

    await _flush_checking_version(session, task, expected_version)

    # Служебные записи — после записи задачи и в той же транзакции. Тип записи выбирает
    # сценарий дела по полю, и поле без записи остаться не может: изменение, не
    # оставившее записи, не доходит до ленты и до открытого экрана (TRK#152).
    # Номера записей собираются здесь же, а не пересчитываются потом запросом: они
    # известны в момент подшивки, и второй проход по делу ради них был бы запросом за
    # тем, что уже держали в руках.
    #
    # `action_id` разрешается один раз, до цикла: сгенерированный внутри цикла достался
    # бы каждой записи своим значением, и семь правок одним вызовом развалились бы на
    # семь разных действий — ровно то, чего признак обязан не делать (TRK-118).
    resolved_action_id = action_id if action_id is not None else uuid.uuid4()
    filed: list[int] = []
    for change in recorded:
        field = TaskField(change.field)
        if field is TaskField.STATUS:
            assert status_change is not None
            from_status, to_status, reason = status_change
            entry = await case_service.record_status_changed(
                session,
                task,
                actor=actor,
                from_status=from_status,
                to_status=to_status,
                reason=reason,
                action_id=resolved_action_id,
            )
        elif field is TaskField.ASSIGNEE:
            entry = await case_service.record_assignee_changed(
                session,
                task,
                actor=actor,
                before=change.before,
                after=change.after,
                action_id=resolved_action_id,
            )
        elif field in BACKLOG_ONLY_FIELDS:
            entry = await case_service.record_section_changed(
                session,
                task,
                actor=actor,
                field=field,
                before=change.before,
                after=change.after,
                check_no=change.check_no,
                action_id=resolved_action_id,
            )
        else:
            # Обвязка: `priority`, `area`, `not_before` и `decisions`. Ветка без условия
            # намеренно — новое поле карточки получит запись само, а не окажется тихо немым
            # в ленте.
            entry = await case_service.record_field_changed(
                session,
                task,
                actor=actor,
                field=field,
                before=change.before,
                after=change.after,
                action_id=resolved_action_id,
            )
        filed.append(entry.no)
    return TaskMutation(task=task, changes=tuple(recorded), entries=tuple(filed))


# --- Внутреннее -----------------------------------------------------------------------


def _change(field: TaskField, before: Any, after: Any, edit: CheckEdit | None) -> TaskChange:
    """Одно изменение в виде для записи в дело.

    У точечной правки «было / стало» — это тексты самой проверки: списки целиком тут
    были бы копией того, что и так лежит в задаче, а разошедшимся с нею оказался бы
    именно нужный текст.
    """
    if field is not TaskField.CHECKS or edit is None:
        return TaskChange(field=field.value, before=_json(before), after=_json(after))
    position = edit.no - FIRST_CHECK_NUMBER
    return TaskChange(
        field=field.value,
        before=_json(before[position]),
        after=_json(after[position]),
        check_no=edit.no,
    )


async def _transition_facts(
    session: AsyncSession,
    task: Task,
    to_status: TaskStatus,
    reason: str | None,
    *,
    requester: str | None,
    closing: bool = False,
) -> TransitionFacts:
    """Собирает факты для проверок перехода из состояния задачи, дела и связей.

    Точка подключения новой проверки: факт, которому нужна база, считается здесь
    запросом и кладётся в новое поле `TransitionFacts`.

    Все факты читаются под уже занятой очередью изменений (`apply_task_changes`), и
    новый обязан читаться там же: факт, посчитанный до неё, устаревал бы прямо между
    проверкой и фиксацией — ровно так закрытый родитель получал бы открытого ребёнка.

    Каждый факт считается **только когда он нужен** — по `task.status` и `to_status`.
    Иначе любой переход в `backlog` платил бы запросами за сводку, вердикты, блокеры и
    детей, которых его проверки даже не смотрят. Незаполненный факт при этом запрещает
    переход, а не пропускает его, — за это отвечают значения по умолчанию в
    `TransitionFacts`.
    """
    from_status = task.status
    has_summary = False
    if from_status is TaskStatus.IN_PROGRESS:
        has_summary = await case_service.has_summary_since(session, task, TaskStatus.IN_PROGRESS)
    pending_checks: list[CheckGap] | None = None
    if from_status is TaskStatus.IN_PROGRESS and to_status is TaskStatus.DONE:
        pending_checks = await case_service.verdict_gaps(session, task)
    blockers: list[str] | None = None
    blocking_questions: list[str] | None = None
    deferred: bool | None = None
    if to_status is TaskStatus.IN_PROGRESS:
        blockers = await links_service.open_blockers(session, task)
        # Блокер закрытого агенту проекта держит вход, но его ключ вызову не положен (TRK-753).
        blockers = closed_refs.mask_addresses(blockers, await closed_refs.closed_keys(session))
        blocking_questions = closed_refs.mask_addresses(
            await case_service.open_blocking_question_refs(session, task),
            await closed_refs.closed_keys(session),
        )
        # Момент — из объекта задачи, уже с полями этого вызова; сравнивает его база.
        deferred = await TaskRepository(session).is_deferred(task.not_before)
    children: list[str] | None = None
    discussions: list[str] | None = None
    if is_closed(to_status):
        children = await links_service.unclosed_children(session, task)
        discussions = await DiscussionRepository(session).unclosed_of_task(task.id)
        discussions = closed_refs.mask_addresses(
            discussions, await closed_refs.closed_keys(session)
        )
    return TransitionFacts(
        key=task.key,
        from_status=from_status,
        to_status=to_status,
        reason=reason,
        sections=section_values(
            {
                TaskField.GOAL: task.goal,
                TaskField.CONTEXT: task.context,
                TaskField.CONSTRAINTS: task.constraints,
                TaskField.OUTPUT: task.output,
            }
        ),
        checks=tuple(task.checks),
        has_summary_since_in_progress=has_summary,
        checks_without_passed_verdict=pending_checks,
        open_blockers=blockers,
        open_blocking_questions=blocking_questions,
        unclosed_children=children,
        open_discussions=discussions,
        closing=closing,
        # Исполнитель — уже после полей этого вызова: переход проверяется после их
        # применения. Оба факта дешёвые и нужны только входу в `in_progress`, но
        # кладутся всегда: считать их незачем, а проверка сама смотрит на `to_status`.
        assignee=task.assignee,
        requester=requester,
        deferred=deferred,
        not_before=task.not_before,
    )


async def _resolve_area(
    session: AsyncSession,
    *,
    project: Project,
    address: str | None,
    current: Area | None,
) -> Area | None:
    """Область по адресу для поля задачи: есть, того же проекта, не в архиве.

    Порядок отказов: `area_not_found` (или `project_not_found` для проекта, которого
    нет), затем `area_project_mismatch`, затем `area_archived`. Область, которая
    уже стоит у задачи, архив не проверяет: поле остаётся как есть, а снять её можно
    всегда (`address is None`).
    """
    if address is None:
        return None
    area = await areas_service.get_area(session, address)
    if current is not None and current.id == area.id:
        return area
    if area.project_id != project.id:
        raise AreaProjectMismatchError(
            details={
                "area": area.address,
                "task_project": project.key,
                "area_project": area.project.key,
            }
        )
    await freeze.ensure_unfrozen(session, areas=(area,))
    return area


async def _area_required(
    session: AsyncSession, *, project: Project, actor: Actor, key: str | None = None
) -> AreaRequiredError:
    """Отказ `area_required`: проект и адреса его неархивных областей — выбор за агентом."""
    listed = await areas_service.list_areas(session, project, actor=actor)
    details: dict[str, object] = {
        "project": project.key,
        "areas": [item.address for item in listed],
    }
    if key is not None:
        details["key"] = key
    return AreaRequiredError(details=details)


async def _resolve_required_area(
    session: AsyncSession, *, project: Project, address: str | None, actor: Actor
) -> Area:
    """Область новой задачи (создание, перенос): без адреса — `area_required`."""
    if address is None:
        raise await _area_required(session, project=project, actor=actor)
    area = await _resolve_area(session, project=project, address=address, current=None)
    assert area is not None
    return area


def _ensure_version(task: Task, expected_version: int | None) -> None:
    """Оптимистичная блокировка до записи. `None` означает «клиент версию не прислал»."""
    if expected_version is not None and expected_version != task.version:
        raise TaskVersionConflictError(
            details={"key": task.key, "expected": expected_version, "actual": task.version},
        )


async def _flush_checking_version(
    session: AsyncSession,
    task: Task,
    expected_version: int | None,
) -> None:
    """Записывает задачу; `UPDATE ... WHERE version = :seen` ловит гонку с чужой правкой.

    `StaleDataError` означает, что между нашим чтением и записью строку изменил кто-то
    другой: сравнение в Python это не поймало, потому что смотрело на уже устаревший
    объект. `IntegrityError` пропускается наверх как есть — его переводит в `conflict`
    обработчик ошибок.
    """
    try:
        await session.flush()
    except StaleDataError as exc:
        raise TaskVersionConflictError(
            details={
                "key": task.key,
                "expected": expected_version if expected_version is not None else task.version,
                "reason": "concurrent_update",
            },
        ) from exc
    except IntegrityError:
        raise


def _ensure_editable(task: Task, given: dict[TaskField, Any]) -> None:
    """Закрытая задача не меняется; название, описание и разделы — только в `backlog`.

    Проверяется факт запроса, а не факт изменения: правка `goal` в `open` отклоняется,
    даже если прислали то же значение. Иначе клиент получил бы `200` на действие,
    которое в другой раз получит `409`, и не понял бы правила.
    """
    if is_closed(task.status):
        raise TaskClosedError(
            details={
                "key": task.key,
                "status": task.status.value,
                "fields": [field.value for field in given],
            },
        )
    allowed = editable_fields(task.status)
    locked = [field.value for field in given if field not in allowed]
    if locked:
        raise TaskFieldLockedError(
            details={
                "key": task.key,
                "status": task.status.value,
                "fields": locked,
                "editable_in": [TaskStatus.BACKLOG.value],
            },
        )


def _same(before: Any, after: Any) -> bool:
    """Списки сравниваются по порядку: перестановка проверок или тегов — тоже изменение."""
    if isinstance(before, list | tuple) and isinstance(after, list | tuple):
        return list(before) == list(after)
    return before == after


def _json(value: Any) -> Any:
    """«Было» и «стало» в том виде, в каком уедут в `payload`: перечисление и момент — строкой."""
    if isinstance(value, TaskPriority | TaskStatus):
        return value.value
    if isinstance(value, datetime):
        return moment_text(value)
    if isinstance(value, list | tuple):
        return list(value)
    return value
