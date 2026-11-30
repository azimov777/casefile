"""Дело: записи агента, служебные записи и чтение — у задачи и у проекта.

## Одна точка подшивки

Любая запись — и агентская, и служебная, в дело задачи и в дело проекта — попадает в
дело через `_append`. Тип
служебной записи выводится из сценария (`record_status_changed` пишет
`status_changed`), а не передаётся вызывающим кодом: два независимых словаря имён
разъехались бы, и новое действие молча осталось бы без записи.

Автор записи — автор действия из аутентификации (`Actor.author`), а не сам трекер:
преемнику важно, **кто** перевёл задачу и **кто** поправил раздел. Род `tracker`
остаётся тому, что трекер делает без запроса — первичной инициализации.

Методов правки и удаления здесь нет и не будет.

## Что проверяет домен, а что сценарий

Форму записи (тип, заголовок, части сводки, номер проверки, разбор ссылок) проверяет
`app/domain/case.py` — без базы, одинаково для REST и MCP. Сценарию остаётся то, на что
нужен запрос: есть ли такие участники, существует ли запись, на которую ссылаются, и
вопрос ли это. Замечания обеих проверок приходят одним кодом `entry_fields_invalid` и
одним списком `details.fields`: клиенту незачем знать, на каком шаге его остановили.

## Записи в закрытую задачу подшиваются

`done` и `cancelled` запрещают менять поля и связи, но не дело (TRK#127):
человек и сторонний агент дописывают в закрытую задачу `note`, `finding` и `answer`.
Поэтому проверки статуса здесь нет — и это не забытая проверка.

## `action_id` — признак одного действия (TRK-118)

`_append` — точка, где он и присваивается: не передан вызывающим — генерируется
здесь, `uuid.uuid4()`. Одиночным подшивкам (`add_summary`, `ask`, `record_created` и
так далее вне пакетной подшивки) этого достаточно — вызов подшивает одну запись, и
у неё одно значение. Пакетным сценариям (`apply_task_changes`, `close_task` в
`app/services/tasks.py`, `_record_on_both_sides` в `app/services/links.py`)
достаточности нет: им нужно одно значение на **все** свои записи, и они генерируют
его сами, до первого вызова сюда, и передают явно в каждый — подробности в
`app/db/models/entry.py`.

## Дело проекта

Та же механика, что у задачи (TRK#137): одна таблица, одна
точка подшивки, одна лента. Отличаются набор типов (`build_project_entry` в домене) и
номер: `no` считается внутри проекта под блокировкой строки проекта. Права — набор
`task`, как у записей дела задачи: «любую запись может сделать любой участник». Служебные
записи проекта — `created` при заведении и `field_changed` при правке карточки — ставит
`app/services/projects.py`, записи об атрибутах (`attribute_created`, `attribute_changed`,
`attribute_removed`) — `app/services/attributes.py`, записи архива (`archived`, `restored`)
— тоже `app/services/projects.py`.

## Дело области

Механика дела проекта целиком (TRK#57, раздел 5): те же
типы, те же служебные записи, та же замена решений и заметок со статусом при чтении,
номер внутри области под блокировкой её строки. Поэтому функции дела проекта принимают
владельцем и область (`CaseOwner`, `app/services/decisions.py`), а не дублируются:
различаются только заголовки служебных записей («Area archived») и выборка по владельцу.
Служебные записи области ставит `app/services/areas.py`.

## Дело обсуждения

Четвёртый владелец (решение `TRK#51`, п. 2), та же точка подшивки `_append` и та же
лента. Записи — вопрос, ответ, заметка и итог (`append_discussion_entry`), форму
проверяет `build_entry` с контекстом обсуждения; номер вопроса у ответа ищется в деле
**этого** обсуждения. Закрытое обсуждение заморожено той же проверкой, что архив
(`app/services/freeze.py`), и подшивка в него отказывает `discussion_closed`.
Служебные записи — `created`, `attached`/`detached` и `closed` — ставит
`app/services/discussions.py`.
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.locks import lock_changes
from app.db.models.area import Area
from app.db.models.author import created_by_columns
from app.db.models.discussion import Discussion
from app.db.models.entry import Entry
from app.db.models.participant import Participant
from app.db.models.project import Project
from app.db.models.task import Task
from app.db.pagination import (
    MIN_PAGE_SIZE,
    InvalidCursorError,
    InvalidPageSizeError,
    Page,
    decode_sort_cursor,
    resolve_limit,
)
from app.db.project_scope import require_open
from app.db.repositories import (
    AreaRepository,
    DiscussionRepository,
    EntryRepository,
    ParticipantRepository,
    ProjectRepository,
    TaskRepository,
)
from app.db.repositories import ref_titles as ref_titles_repository
from app.db.wakeup import journal_wakeup
from app.domain.area_links import AreaLinkKind, see_also_phrase
from app.domain.areas import is_area_address, parse_area_address
from app.domain.authors import AuthorKind
from app.domain.case import (
    AGENT_ENTRY_TYPES,
    CLOSING_SUMMARY_PART,
    CLOSING_WITHOUT_ANSWER,
    DRAFT_FIELD,
    HEADING_PAGE_LIMIT,
    INCOMPLETE_OUTCOMES,
    REPLACEABLE_ENTRY_TYPES,
    SUPERSEDES_FIELD,
    AreaEntryRef,
    DiscussionEntryRef,
    DiscussionRef,
    EntryContext,
    EntryDraft,
    EntryHeading,
    EntryRef,
    EntryTarget,
    EntryType,
    ProjectEntryRef,
    QuestionOrder,
    TargetKind,
    TaskRef,
    TrackerRef,
    VerdictOutcome,
    WarningCheck,
    answer_outcome,
    build_entry,
    build_project_entry,
    continuation_key,
    draft_address,
    entry_target,
    format_entry_ref,
    is_blocking_question,
    mark_outdated_verdicts,
    open_warning,
    parse_ref,
    superseded_numbers,
    warning_title,
)
from app.domain.discussions import CONCLUSION_PARTS, parse_discussion_address
from app.domain.errors import (
    AcceptanceByCloserError,
    ActorNotAddressableError,
    AddresseeWithAnyAddresseeError,
    EntryFieldsInvalidError,
    EntryNotFoundError,
    WarningNotOpenError,
)
from app.domain.fields import FieldProblem, FieldProblems
from app.domain.links import LinkKind, other_side_phrase
from app.domain.participants import ParticipantKind
from app.domain.project_access import UNRESTRICTED, ProjectAccess, mask_closed_keys
from app.domain.tasks import (
    FIRST_CHECK_NUMBER,
    CheckGap,
    CheckGapReason,
    TaskFeatures,
    TaskField,
    TaskStatus,
    checks_without_verdict,
)
from app.services import closed_refs, freeze
from app.services import decisions as decisions_service
from app.services import files as files_service
from app.services import participants as participants_service
from app.services.auth import Actor

# Владелец дела без хода работы и его имя объявлены у знания (`app/services/decisions.py`):
# этот модуль импортирует тот, а не наоборот. Отсюда их берут прежним путём.
from app.services.decisions import CaseOwner as CaseOwner
from app.services.decisions import owner_name as owner_name


def _owner_word(owner: CaseOwner) -> str:
    """Слово владельца в заголовках служебных записей: «Project created», «Area created»."""
    return "Area" if isinstance(owner, Area) else "Project"


# --- Чтение ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TaskEntry:
    """Запись вместе с ключом её задачи.

    У записи связи с задачей нет, только `task_id`: читающему вопрос во «входящей»
    нужен адрес, по которому идти за делом, и собирать его из второго запроса на
    каждую строку страницы значило бы платить N+1 за поле из четырёх символов.
    """

    entry: Entry
    task_key: str


@dataclass(frozen=True, slots=True)
class CasePage(Page[Entry]):
    """Страница дела проекта или области и статусы её записей, посчитанные при чтении.

    `standings` — по номеру записи, только у решений и заметок (решение TRK#48, раздел 2;
    у области — TRK#57, раздел 5): у остальных типов статуса нет, и номера в словаре нет.
    """

    standings: Mapping[int, decisions_service.Standing] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TaskCasePage(Page[Entry]):
    """Страница дела задачи и подъёмы её черновиков, посчитанные при чтении.

    `lifts` — по номеру записи, только у черновиков (решение TRK#57, раздел 8): адреса
    записей дела адресата, которые называют черновик в `refs`; пустой список — черновик не
    поднят. У остальных записей номера в словаре нет.
    """

    lifts: Mapping[int, list[str]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AnsweredQuestion:
    """Вопрос из выдачи поперёк задач вместе с ответами на него.

    Ответы едут со страницей, а не отдельным запросом клиента на каждую задачу: история
    вопросов без них бессмысленна, а собирать их по делам — запрос на строку. Пустой
    список означает «ответа нет», то есть вопрос открыт.
    """

    entry: Entry
    task_key: str
    answers: list[Entry]


async def list_entries(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    nos: Sequence[int] | None = None,
    types: Sequence[EntryType] | None = None,
    after_no: int | None = None,
    since: datetime | None = None,
    newest: bool = False,
    limit: int | None = None,
    cursor: str | None = None,
) -> TaskCasePage:
    """Записи задачи страницами в порядке `no`, с телами и нагрузкой.

    `since` — записи, поданные не раньше момента; `newest` — страницы с конца дела, внутри
    страницы по возрастанию `no` (`get_task_case`).

    Фильтры сужают выборку вместе: `types` без `after_no` даёт все сводки дела,
    `after_no` без `types` — всё, что случилось после названной записи. У черновиков
    страницы — их подъёмы (`draft_lifts`); запрос за ними делается, только если черновики
    на странице есть.
    """
    page = await EntryRepository(session).list_page(
        task.id,
        nos=nos,
        types=types,
        after_no=after_no,
        since=since,
        newest=newest,
        limit=limit,
        cursor=cursor,
    )
    lifts = await draft_lifts(session, task, page.items)
    await closed_refs.mask_entries(session, page.items, actor.project_access)
    return TaskCasePage(items=page.items, next_cursor=page.next_cursor, lifts=lifts)


async def count_entries(session: AsyncSession, task: Task) -> int:
    """Число записей дела задачи, всех типов: число для `get_task_case`."""
    return await EntryRepository(session).count_for_task(task.id)


async def count_owner_entries(session: AsyncSession, owner: CaseOwner) -> int:
    """Число записей дела проекта или области, всех типов: число для `get_project_case`."""
    repository = EntryRepository(session)
    if isinstance(owner, Area):
        return await repository.count_for_area(owner.id)
    return await repository.count_for_project(owner.id)


async def count_discussion_entries(session: AsyncSession, discussion: Discussion) -> int:
    """Число записей дела обсуждения, всех типов."""
    return await EntryRepository(session).count_for_discussion(discussion.id)


def cursor_is_newest(cursor: str | None) -> bool:
    """Курсор страницы с конца дела: он несёт два ключа, прямой — один."""
    if cursor is None:
        return False
    try:
        decode_sort_cursor(cursor, arity=2)
    except InvalidCursorError:
        return False
    return True


async def read_entry(session: AsyncSession, task: Task, no: int, *, actor: Actor) -> Entry:
    """Одна запись по номеру внутри задачи — адрес из ссылки `TRK-42#12`."""
    entry = await EntryRepository(session).get_by_no(task.id, no)
    if entry is None:
        raise EntryNotFoundError(details={"key": task.key, "no": no})
    await closed_refs.mask_entries(session, [entry], actor.project_access)
    return entry


async def draft_lifts(
    session: AsyncSession, task: Task, entries: Sequence[Entry]
) -> dict[int, list[str]]:
    """Подъёмы черновиков среди записей задачи: номер черновика → адреса записей дела
    адресата, которые называют его в `refs` (`TRK/mcp#5`); пустой список — не поднят.

    Считаются при чтении и нигде не хранятся (решение TRK#57, раздел 8): подъём — запись
    в чужом деле, и дело задачи о нём ничего не пишет. Записи, которые не черновики, в
    словарь не попадают; без черновиков запроса нет вовсе.
    """
    drafts = {entry.no for entry in entries if draft_address(entry.type, entry.payload) is not None}
    if not drafts:
        return {}
    lifts: dict[int, list[str]] = {}
    for no, address, lifted in await EntryRepository(session).draft_lifts(task.id, drafts):
        named = lifts.setdefault(no, [])
        if lifted is not None:
            named.append(format_entry_ref(address, lifted))
    return lifts


async def count_open_drafts(session: AsyncSession, task: Task) -> int:
    """Признак `open_drafts`: сколько черновиков задачи не поднято ни одной записью дела
    адресата. Запрос тот же, что у строки и отбора поиска (`open_draft_count`)."""
    return await EntryRepository(session).count_open_drafts(task.id)


async def case_index(session: AsyncSession, task: Task, *, actor: Actor) -> list[EntryHeading]:
    """Опись дела: заголовки всех записей без тел. Часть пакета преемника.

    Устаревшие вердикты помечаются здесь, а не в запросе: признак считается по порядку
    записей — «вердикт подшит до того, как его проверку переписали», — и это правило
    домена, а не выборка из базы (`app/domain/case.py`, `mark_outdated_verdicts`).
    Опись и так приходит целиком и упорядоченной, второго запроса пометка не стоит.
    """
    headings = mark_outdated_verdicts(await EntryRepository(session).headings(task.id))
    return await closed_refs.mask_headings(session, headings, actor.project_access)


@dataclass(frozen=True, slots=True)
class HeadingRow:
    """Строка страницы описи: заголовок записи и то, на что она ссылается."""

    heading: EntryHeading
    target: EntryTarget | None


@dataclass(frozen=True, slots=True)
class HeadingPage(Page[HeadingRow]):
    """Страница описи дела задачи; `total` — число записей по отбору на момент чтения."""


async def list_headings(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    types: Sequence[EntryType] | None = None,
    after_no: int | None = None,
    only_open: bool = False,
    limit: int | None = None,
    cursor: str | None = None,
) -> HeadingPage:
    """Опись дела задачи страницами без тел: строка, цель записи и число всех по отбору.

    Размер страницы — не больше `HEADING_PAGE_LIMIT`; больший отказывается так же, как
    выход за границы общей пагинации. Название цели-задачи и цели-обсуждения берётся
    одним запросом на страницу, после того как ключи закрытых проектов замаскированы:
    у закрытого адресата названия нет.
    """
    size = _heading_page_size(limit)
    page = await EntryRepository(session).heading_page(
        task.id,
        types=types,
        after_no=after_no,
        only_open=only_open,
        limit=size,
        cursor=cursor,
    )
    rows = await _heading_rows(session, page.items, actor=actor)
    return HeadingPage(items=rows, next_cursor=page.next_cursor, total=page.total)


def _heading_page_size(limit: int | None) -> int:
    """Размер страницы описи: не больше `HEADING_PAGE_LIMIT`, больший отказывается так же,
    как выход за границы общей пагинации."""
    size = resolve_limit(limit)
    if size > HEADING_PAGE_LIMIT:
        raise InvalidPageSizeError(
            details={"limit": size, "min": MIN_PAGE_SIZE, "max": HEADING_PAGE_LIMIT}
        )
    return size


async def heading_rows(
    session: AsyncSession, items: Sequence[EntryHeading], *, actor: Actor
) -> list[HeadingRow]:
    """Строки описи для уже прочитанных заголовков: пакет задачи берёт так последние."""
    return await _heading_rows(session, items, actor=actor)


async def _heading_rows(
    session: AsyncSession, items: Sequence[EntryHeading], *, actor: Actor
) -> list[HeadingRow]:
    """Строки страницы описи: заголовки с замаскированными ключами закрытых проектов и
    целью записи с названием."""
    headings = await closed_refs.mask_headings(session, items, actor.project_access)
    targets = [entry_target(item.facts) for item in headings]
    titles = await _target_titles(session, [t for t in targets if t is not None])
    return [
        HeadingRow(
            heading=item,
            target=None
            if target is None
            else replace(target, title=titles.get(_title_key(target))),
        )
        for item, target in zip(headings, targets, strict=True)
    ]


@dataclass(frozen=True, slots=True)
class CaseHeadingPage(HeadingPage):
    """Страница описи дела проекта или области; `standings` — по номеру записи, только у
    решений и заметок, как у `CasePage`."""

    standings: Mapping[int, decisions_service.Standing] = field(default_factory=dict)


async def list_project_headings(
    session: AsyncSession,
    owner: CaseOwner,
    *,
    actor: Actor,
    types: Sequence[EntryType] | None = None,
    text: str | None = None,
    in_force: bool | None = None,
    after_no: int | None = None,
    limit: int | None = None,
    cursor: str | None = None,
) -> CaseHeadingPage:
    """Опись дела проекта или области страницами без тел: строка, статус решения и заметки
    и число всех по отбору. Отбор `in_force` — тот же, что у `list_project_entries`:
    `True` — действующие решения и заметки, `False` — не действующие, `None` — без
    условия. Размер страницы — не больше `HEADING_PAGE_LIMIT`.
    """
    size = _heading_page_size(limit)
    standings = None
    exclude_nos: frozenset[int] = frozenset()
    nos: Sequence[int] | None = None
    if in_force is not None:
        standings = await decisions_service.case_standings(session, owner)
        if in_force:
            types = sorted(
                REPLACEABLE_ENTRY_TYPES
                if types is None
                else REPLACEABLE_ENTRY_TYPES.intersection(types)
            )
            exclude_nos = standings.not_in_force
        else:
            nos = sorted(standings.not_in_force)
    owned = Entry.area_id == owner.id if isinstance(owner, Area) else Entry.project_id == owner.id
    page = await EntryRepository(session).owned_heading_page(
        owned,
        nos=nos,
        types=types,
        text=text,
        exclude_nos=exclude_nos,
        after_no=after_no,
        limit=size,
        cursor=cursor,
    )
    replaceable = [item for item in page.items if item.type in REPLACEABLE_ENTRY_TYPES]
    if standings is None and replaceable:
        standings = await decisions_service.case_standings(session, owner)
    rows = await _heading_rows(session, page.items, actor=actor)
    return CaseHeadingPage(
        items=rows,
        next_cursor=page.next_cursor,
        total=page.total,
        standings={}
        if standings is None
        else {item.no: standings.of_number(item.no) for item in replaceable},
    )


async def ref_titles(session: AsyncSession, refs: Iterable[str], *, actor: Actor) -> dict[str, str]:
    """Названия целей ссылок страницы записей: ссылка как записана → заголовок цели.

    Одна выборка на вид цели для всей страницы (`ref_titles.titles_of`), а не на ссылку.
    Названия нет у URL, у ссылки на то, чего нет, и у цели в закрытом агенту проекте
    (TRK/mcp#78): закрытый проект не называется ни ключом, ни заголовком. Строка, которую
    разобрать нельзя (старая запись с `refs: ["7"]`), остаётся без названия.
    """
    parsed: dict[str, TrackerRef] = {}
    for ref in set(refs):
        try:
            found = parse_ref(ref)
        except FieldProblem:
            continue
        if found is not None:
            parsed[ref] = found
    if not parsed:
        return {}
    keys = await closed_refs.closed_keys(session, actor.project_access)
    named = {ref: found for ref, found in parsed.items() if mask_closed_keys(ref, keys) == ref}
    titles = await ref_titles_repository.titles_of(session, set(named.values()), closed=keys)
    return {
        ref: mask_closed_keys(titles[found], keys)
        for ref, found in named.items()
        if found in titles
    }


async def entry_ref_titles(
    session: AsyncSession,
    entries: Iterable[Entry],
    *,
    actor: Actor,
    lifts: Iterable[str] = (),
) -> dict[str, str]:
    """Названия целей ссылок страницы записей и подъёмов её черновиков: общий шаг всех
    инструментов, что отдают `EntryView` (`read_entries`, `read_project_entries`,
    `wait_journal`, `get_task`)."""
    return await ref_titles(
        session, [ref for item in entries for ref in item.refs] + list(lifts), actor=actor
    )


def _title_key(target: EntryTarget) -> tuple[TargetKind, str | None]:
    return (target.kind, None if target.key is None else target.key.upper())


async def _target_titles(
    session: AsyncSession, targets: Sequence[EntryTarget]
) -> dict[tuple[TargetKind, str | None], str]:
    """Названия задач и обсуждений, на которые ссылаются строки страницы."""
    titles: dict[tuple[TargetKind, str | None], str] = {}
    task_keys = {t.key for t in targets if t.kind is TargetKind.TASK and t.key and "[" not in t.key}
    if task_keys:
        for key, other in (await TaskRepository(session).get_by_keys(sorted(task_keys))).items():
            titles[(TargetKind.TASK, key.upper())] = other.title
    discussions = DiscussionRepository(session)
    for address in {
        t.key for t in targets if t.kind is TargetKind.DISCUSSION and t.key and "[" not in t.key
    }:
        parsed = parse_discussion_address(address)
        found = await discussions.get_by_address(parsed.project_key, parsed.number)
        if found is not None:
            titles[(TargetKind.DISCUSSION, address.upper())] = found.title
    return titles


async def latest_entry_no(session: AsyncSession, task: Task, *, actor: Actor) -> int:
    """Номер последней записи дела — адрес того, что вызывающий только что в него подшил.

    Не общего назначения: годится сразу после подшивки, в той же транзакции, под общей
    блокировкой изменений (`app/db/locks.py`, `lock_changes`) — она не отпускает других
    писателей до конца вызова, и «последняя запись» здесь факт, а не гонка. Так `link` и
    `unlink` называют номер `link_added`/`link_removed`, подшитый в дело **другой**
    задачи, не читая его целиком и не протаскивая номер через сигнатуру `links_service`
    (`TRK/mcp#28`).
    """
    no = await EntryRepository(session).latest_no(task.id)
    assert no is not None  # у любой задачи есть хотя бы `created`
    return no


async def last_summary(session: AsyncSession, task: Task, *, actor: Actor) -> Entry | None:
    """Последняя сводка задачи целиком: точка входа преемника (TRK#153)."""
    return await EntryRepository(session).last_summary(task.id)


async def last_status_change(session: AsyncSession, task: Task, *, actor: Actor) -> Entry | None:
    """Последний переход статуса задачи: причину перехода в опись не кладут, она в записи."""
    return await EntryRepository(session).last_status_change(task.id)


async def open_questions(session: AsyncSession, task: Task, *, actor: Actor) -> list[Entry]:
    """Вопросы задачи без ответа целиком. Из них же считаются оба счётчика признаков."""
    return await EntryRepository(session).open_questions(task.id)


async def open_discussion_questions(
    session: AsyncSession, task: Task, *, actor: Actor
) -> list[tuple[Entry, str]]:
    """Вопросы без ответа в незакрытых обсуждениях задачи — пары «вопрос и адрес
    обсуждения». Из них карточка считает вторую долю признаков вопросов (`features`)."""
    return await EntryRepository(session).open_discussion_questions_of_task(task.id)


async def open_blocking_question_refs(session: AsyncSession, task: Task) -> list[str]:
    """Адреса вопросов, которые держат вход задачи в `in_progress`, — факт проверки входа.

    Две доли, как у признака `open_blocking_questions` (`features`): вопросы с `blocking`
    в деле задачи — `TRK-42#3`, и любой вопрос без ответа в незакрытом обсуждении, к
    которому задача привязана, — `TRK~7#3` (решение `TRK#51`, п. 4). Тот же список
    открытых вопросов и то же доменное `is_blocking_question`, что у признака: отказ на
    входе и признак в карточке обязаны видеть одни и те же вопросы. Адреса, а не номера:
    номер вопроса обсуждения без адреса ничего не называет. Без `actor`: это факт
    перехода, который сценарий считает под уже занятой очередью изменений.
    """
    repository = EntryRepository(session)
    questions = await repository.open_questions(task.id)
    in_task = [
        format_entry_ref(task.key, question.no)
        for question in questions
        if is_blocking_question(question.payload)
    ]
    in_discussions = [
        format_entry_ref(address, question.no)
        for question, address in await repository.open_discussion_questions_of_task(task.id)
    ]
    return in_task + in_discussions


async def discussion_entries_after_card(
    session: AsyncSession, task: Task, *, actor: Actor
) -> list[str]:
    """Итоги и записи человека в обсуждениях задачи после последней правки её разделов —
    ссылками `TRK~7#5`, для блока `state` (решение `TRK#51`, п. 5)."""
    return await EntryRepository(session).discussion_entries_after_card(task.id)


async def open_remarks(session: AsyncSession, task: Task, *, actor: Actor) -> list[Entry]:
    """Замечания задачи без резолюции целиком. Из них же считается признак `open_remarks`.

    Приезжают в пакете преемника рядом с открытыми вопросами (TRK#153): агент
    с чистым контекстом обязан увидеть «вышло не то» одним вызовом, а не найти его в
    описи среди двух десятков строк.
    """
    return await EntryRepository(session).open_remarks(task.id)


def features(
    questions: Sequence[Entry],
    summary: Entry | None,
    index: Sequence[EntryHeading],
    *,
    blocked: bool,
    deferred: bool,
    discussion_questions: Sequence[Entry],
    open_drafts: int,
    remarks: Sequence[Entry] = (),
) -> TaskFeatures:
    """Вычисляемые признаки из уже прочитанного, без новых запросов.

    Чистая функция, а не ещё один поход в базу: и список открытых вопросов, и последняя
    сводка уже прочитаны для пакета преемника, а счётчики — это их длина и время.

    `blocked` приезжает готовым и **без значения по умолчанию**: считается он из связей,
    которых дело не знает, а умолчание `False` сделало бы забытый аргумент признаком,
    который врёт. Кто его считает — `app/services/links.py`, `blocked`. `deferred` — по
    тому же правилу: его считает база по своим часам (`app/db/repositories/tasks.py`,
    `deferred_now`).

    Признак «вопрос блокирующий» берётся из домена (`is_blocking_question`), а не
    проверяется здесь по месту: тот же признак поиск считает запросом, и третьей формы
    одного определения быть не должно. По той же причине открытое предупреждение
    читается из описи доменной `open_warning`.

    `discussion_questions` — вопросы без ответа в незакрытых обсуждениях задачи
    (`open_discussion_questions`), тоже **без умолчания**: они входят в оба счётчика —
    признака `blocking` у вопроса обсуждения нет, держит любой (решение `TRK#51`, п. 4).
    Двойник в поиске — `app/db/repositories/search.py`, `open_question_total`.

    `open_drafts` — тоже готовым и без умолчания: подъём черновика — запись в деле
    адресата, которого пакет задачи не читает, и считает его запрос `count_open_drafts`,
    тот же, что у поиска.
    """
    return TaskFeatures(
        blocked=blocked,
        deferred=deferred,
        open_questions=len(questions) + len(discussion_questions),
        open_blocking_questions=sum(
            1 for question in questions if is_blocking_question(question.payload)
        )
        + len(discussion_questions),
        open_remarks=len(remarks),
        open_warnings=0 if open_warning(index) is None else 1,
        open_drafts=open_drafts,
        last_summary_at=summary.created_at if summary is not None else None,
        last_entry_at=_last_entry_at(index),
    )


def _last_entry_at(index: Sequence[EntryHeading]) -> datetime | None:
    """Время последней записи агента или человека — из уже прочитанной описи.

    Питоновский двойник запроса `last_entry_at` в `app/db/repositories/entries.py`:
    карточка считает признак из описи, которую и так читает для пакета преемника,
    список — подзапросом. Учтённый набор типов у обоих один и тот же, `AGENT_ENTRY_TYPES`,
    и это единственное, что удерживает их от расхождения.

    Опись приходит целиком и по возрастанию номера, поэтому нужная запись — последняя
    учтённая с конца.
    """
    for heading in reversed(index):
        if heading.type in AGENT_ENTRY_TYPES:
            return heading.created_at
    return None


async def list_questions(
    session: AsyncSession,
    *,
    actor: Actor,
    addressee: str | None = None,
    project: Project | None = None,
    any_addressee: bool = False,
    blocking: bool | None = None,
    open_only: bool = True,
    order: QuestionOrder = QuestionOrder.OLDEST,
    limit: int | None = None,
    cursor: str | None = None,
) -> Page[AnsweredQuestion]:
    """«Входящая» и история: вопросы поперёк задач с фильтрами (TRK#145).

    Адресат по умолчанию — участник, чьим токеном сделан запрос. У общего агентского
    токена участника нет, и адресовать временного агента нельзя вовсе: пустой список
    в этом случае молча соврал бы, что вопросов не пришло, поэтому это отказ.
    `any_addressee` снимает условие адресата явно — тогда и отказывать не в чем; вместе
    с названным адресатом это противоречие, а не уточнение, и тоже отказ.

    Названный адресат ищется в реестре, а не подставляется в фильтр как есть: опечатка
    в имени иначе дала бы пустую «входящую», неотличимую от отсутствия вопросов.

    Каждый вопрос едет с ответами на него — вторым запросом на всю страницу; у выдачи
    одних открытых вопросов ответов нет, и этот запрос не делается.

    Вопросы в задачах архивных проектов сюда не попадают, пока проект не назван
    `project` (TRK#99): так же, как задачи в поиске (TRK#162).
    """
    name: str | None
    if any_addressee:
        if addressee is not None:
            raise AddresseeWithAnyAddresseeError(details={"addressee": addressee})
        name = None
    elif addressee is None:
        if actor.participant is None:
            raise ActorNotAddressableError(details={"signature": actor.author.signature})
        name = actor.participant.name
    else:
        name = (await participants_service.get_participant(session, addressee)).name
    repository = EntryRepository(session)
    page = await repository.questions_page(
        addressee=name,
        project_id=project.id if project is not None else None,
        access=actor.project_access,
        blocking=blocking,
        open_only=open_only,
        order=order,
        limit=limit,
        cursor=cursor,
    )
    # У открытых вопросов ответов нет по определению открытости: второй запрос
    # «входящей» ничего бы не нашёл, и платить за него незачем.
    answers = {} if open_only else await repository.answers_to([e for e, _ in page.items])
    return Page(
        items=[
            AnsweredQuestion(
                entry=entry, task_key=key, answers=answers.get((entry.task_id, entry.no), [])
            )
            for entry, key in page.items
        ],
        next_cursor=page.next_cursor,
    )


async def list_remarks(
    session: AsyncSession,
    *,
    actor: Actor,
    author: str | None = None,
    project: Project | None = None,
    open_only: bool = True,
    limit: int | None = None,
    cursor: str | None = None,
) -> Page[TaskEntry]:
    """Замечания поперёк задач с фильтрами (TRK#135).

    Умолчания у автора нет, в отличие от адресата у вопросов, и это решение, а не
    пропуск: вопрос ждёт того, кому задан, а замечание — того, кто ведёт задачу.
    «Показать мои» было бы неверной точкой зрения для агента, а «показать все» верна для
    обоих: человек уточняет автора, агент читает всё.

    Автор не разрешается по реестру, тоже намеренно: подписью бывает и метка временного
    агента, которой в реестре нет, — требовать существования значило бы запретить отбор
    по половине законных авторов. Строка канонизируется так же, как имена и метки, —
    иначе `Owner` и `owner` дали бы разные выдачи на одних данных.

    Замечания в задачах архивных проектов — только с названным `project`, как вопросы.
    """
    page = await EntryRepository(session).remarks_page(
        author=None if author is None else author.strip().lower(),
        project_id=project.id if project is not None else None,
        access=actor.project_access,
        open_only=open_only,
        limit=limit,
        cursor=cursor,
    )
    return Page(
        items=[TaskEntry(entry=entry, task_key=key) for entry, key in page.items],
        next_cursor=page.next_cursor,
    )


async def count_open_warnings(
    session: AsyncSession, *, access: ProjectAccess = UNRESTRICTED
) -> int:
    """Сколько задач несут открытое предупреждение — число для первого экрана.

    Адресата у предупреждения нет, как и у замечания: число одно на установку, его видит
    любой вошедший. Задачи архивных проектов не считаются (TRK#146).
    """
    return await EntryRepository(session).count_open_warnings(access)


async def count_open_questions(
    session: AsyncSession, *, participant: Participant, access: ProjectAccess = UNRESTRICTED
) -> int:
    """Сколько открытых вопросов адресовано участнику.

    Прав не проверяет и адресата не разрешает: принимает уже прочитанного участника,
    потому что зовут её оттуда, где он уже на руках, — с первого экрана
    (`app/services/bootstrap.py`). Отдельный сценарий с собственной проверкой набора
    завёл бы вторую точку входа к тому же числу.
    """
    return await EntryRepository(session).count_questions(addressee=participant.name, access=access)


# --- Что подшивают одним вызовом ------------------------------------------------------
#
# Формы входа, а не записи: значения лежат здесь такими, какими их прислал клиент, и
# проверяет их домен в `build_entry` — как и у одиночных обёрток ниже. Нужны они
# закрытию (`app/services/tasks.py`, `close_task`): оно подшивает несколько записей и
# переводит статус одной транзакцией, и оба интерфейса собирают его вход из этих трёх
# форм, а не каждый из своих.


@dataclass(frozen=True, slots=True)
class EntryFiling:
    """Запись без нагрузки: тип, заголовок, тело, ссылки и у решения или находки —
    адрес подъёма черновика (`draft_for`, решение TRK#57, раздел 8)."""

    type: Any
    title: Any
    body: Any = ""
    refs: Sequence[Any] = ()
    draft_for: Any = None


@dataclass(frozen=True, slots=True)
class VerdictFiling:
    """Исход одной обзорной проверки и доказательство к нему."""

    check_no: Any
    outcome: Any
    evidence: Any = ""


@dataclass(frozen=True, slots=True)
class SummaryFiling:
    """Части закрывающей сводки. Заголовка нет: его выводит домен из `done`.

    Форма одна на всё закрытие, и `unmeasured` в ней обязателен наравне с остальными:
    значение по умолчанию сделало бы «ничего не измерено» невидимым пропуском.
    """

    done: Any
    remaining: Any
    blockers: Any
    next_step: Any
    unmeasured: Any


# --- Записи агента --------------------------------------------------------------------


async def append_entry(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    type: Any,
    title: Any = None,
    body: Any = "",
    payload: dict[str, Any] | None = None,
    refs: Any = (),
    files: Any = (),
    closing: bool = False,
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Подшивает запись агента: форма проверяется доменом, существование — здесь.

    `files` — идентификаторы файлов, которые запись прикладывает (TRK-734): вложения
    задаются только при создании записи, потому что запись неизменяема (TRK#127).

    Единственная точка входа для всех типов записей агента в деле задачи. Обёртки ниже
    (`add_summary`, `answer`, `add_verdict`, `add_entry`) существуют ради инструментов MCP,
    у которых один инструмент — один вид действия; своей логики в них нет.

    `closing` доезжает до домена как часть контекста: от него зависит состав частей
    сводки. Снаружи его не задают — он приходит от сценария закрытия, который один и
    знает, что подшивает последнюю запись работы.

    `action_id` доезжает до `_append` как есть: не передан — тот сгенерирует его сам.

    Очередь изменений (`lock_changes`) берётся **до** проверок по базе, а не только в
    `_append`: проверки читают факты, от которых зависит, законна ли запись, — «на
    вопрос ещё не ответили» у снятия вопроса. Без очереди снятие и одновременный ответ
    оба увидели бы вопрос открытым, и в деле оказалось бы снятие поверх ответа. Форма
    записи проверяется раньше: на неё база не нужна, и отказ формы очереди не ждёт.
    """
    draft = build_entry(
        EntryContext(task_key=task.key, checks=task.checks, closing=closing),
        type=type,
        title=title,
        body=body,
        payload=payload,
        refs=refs,
    )
    file_ids = await _attachments(session, files, key=task.key)
    await lock_changes(session)
    await _ensure_targets_exist(session, task, draft, actor=actor)
    if draft.type is EntryType.ACCEPTANCE:
        await _ensure_warning_acceptable(session, task, actor=actor)
    return await _append(
        session,
        task,
        actor=actor,
        type=draft.type,
        title=draft.title,
        body=draft.body,
        payload=draft.payload,
        refs=draft.refs,
        file_ids=file_ids,
        action_id=action_id,
    )


async def add_summary(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    done: Any,
    remaining: Any,
    blockers: Any,
    next_step: Any,
    unmeasured: Any = None,
    closing: bool = False,
    body: Any = "",
    refs: Any = (),
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Справка при передаче: сделано, осталось, что мешает, следующий шаг.

    Заголовка не принимает: он равен первой строке `done`, и второй способ задать
    опись развёл бы её с содержанием. Именно `done`: в описи сводка обязана говорить о
    случившемся, как и все соседние строки.

    При закрытии добавляется `unmeasured` — какую часть цели не измерила ни одна
    проверка. Ключ кладётся в нагрузку **всегда**, когда сводка закрывающая, даже с
    пустым значением: иначе непереданная часть уехала бы в домен как отсутствующая
    и вместо «required» получила бы молчание. Вне закрытия ключа нет — и присланный
    домен отвергнет, а не выбросит молча.
    """
    payload: dict[str, Any] = {
        "done": done,
        "remaining": remaining,
        "blockers": blockers,
        "next_step": next_step,
    }
    if closing or unmeasured is not None:
        payload[CLOSING_SUMMARY_PART] = unmeasured
    return await append_entry(
        session,
        task,
        actor=actor,
        type=EntryType.SUMMARY,
        body=body,
        refs=refs,
        payload=payload,
        closing=closing,
        action_id=action_id,
    )


async def file_legacy_task_question(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    addressees: Sequence[str],
    title: str,
    body: str = "",
    blocking: bool,
) -> Entry:
    """Вопрос в деле задачи в прежней форме — так его подшивали до обсуждений.

    Новый вопрос в деле задачи трекер не принимает (`question_not_a_task_entry`, решение
    `TRK#51`, п. 6), а прежние остаются в делах установок: их читают карточка, признаки,
    выдача вопросов и ответ на них. Эта функция воспроизводит такое дело и нужна только
    демо-данным и тестам; ни маршрут REST, ни инструмент MCP её не зовут. Проверок формы
    нет намеренно: вызывающий — код, а не клиент, и значения у него заведомо законные.
    """
    await lock_changes(session)
    return await _append(
        session,
        task,
        actor=actor,
        type=EntryType.QUESTION,
        title=title,
        body=body,
        payload={"addressees": list(addressees), "blocking": blocking},
    )


async def answer(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    question_no: Any,
    body: Any = "",
    outcome: Any = None,
    replaced_by: Any = None,
    relayed_from: Any = None,
    choice: Any = None,
    refs: Any = (),
    files: Any = (),
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Ответ на вопрос той же задачи. Ответить может кто угодно, ответов может быть много.

    Новых вопросов в деле задачи нет (`TRK#51`, п. 6), а прежние ответ принимают: так их
    закрывает и миграция выпуска с обсуждениями — исходом `withdrawn`. Ответ в обсуждении
    — `answer_in_discussion`.

    Исход по умолчанию — ответ по существу. `withdrawn` и `replaced` закрывают вопрос
    без ответа: снятый или заменённый вопрос уходит из открытых так же, как отвеченный,
    потому что и это запись `answer`. Правила исхода — в домене (`_answer_payload`) и в
    `_check_question_no`; здесь они только передаются дальше.
    """
    return await append_entry(
        session,
        task,
        actor=actor,
        type=EntryType.ANSWER,
        body=body,
        refs=refs,
        files=files,
        payload={
            "question_no": question_no,
            "outcome": outcome,
            "replaced_by": replaced_by,
            "relayed_from": relayed_from,
            "choice": choice,
        },
        action_id=action_id,
    )


async def add_verdict(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    check_no: Any,
    outcome: Any,
    evidence: Any = "",
    refs: Any = (),
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Исход одной обзорной проверки. Доказательство — тело записи."""
    return await append_entry(
        session,
        task,
        actor=actor,
        type=EntryType.VERDICT,
        body=evidence,
        refs=refs,
        payload={"check_no": check_no, "outcome": outcome},
        action_id=action_id,
    )


async def resolve(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    remark_no: Any,
    outcome: Any,
    continuation: Any = None,
    body: Any = "",
    refs: Any = (),
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Резолюция по замечанию: чем разобрано и куда ушла работа.

    Разбирает замечание любой исход, в том числе `needs_detail` (TRK#135).
    Ключ задачи-продолжения принимается только с исходом `accepted` и тогда обязателен —
    это правило домена, здесь оно только передаётся дальше под именем `task`, под каким
    и ляжет в нагрузку.
    """
    return await append_entry(
        session,
        task,
        actor=actor,
        type=EntryType.RESOLUTION,
        body=body,
        refs=refs,
        payload={"remark_no": remark_no, "outcome": outcome, "task": continuation},
        action_id=action_id,
    )


async def add_entry(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    type: Any,
    title: Any,
    body: Any = "",
    refs: Any = (),
    files: Any = (),
    draft_for: Any = None,
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Запись без нагрузки: `decision`, `attempt`, `finding`, `artifact`, `remark`, `note`.

    `draft_for` делает решение или находку черновиком с адресом подъёма (решение TRK#57,
    раздел 8). Не передан — нагрузки нет вовсе, как у записи до черновиков: ключ уезжает в
    домен только присланным, и его отказ у других типов (`not_allowed`) не срабатывает на
    пустом месте.
    """
    return await append_entry(
        session,
        task,
        actor=actor,
        type=type,
        title=title,
        body=body,
        refs=refs,
        files=files,
        payload=None if draft_for is None else {DRAFT_FIELD: draft_for},
        action_id=action_id,
    )


# --- Дело проекта ---------------------------------------------------------------------


async def append_project_entry(
    session: AsyncSession,
    project: CaseOwner,
    *,
    actor: Actor,
    type: Any,
    title: Any,
    body: Any = "",
    refs: Any = (),
    files: Any = (),
    supersedes: Any = None,
) -> Entry:
    """Подшивает запись агента в дело проекта или области: `note`, `decision`, `finding`,
    `artifact`.

    Набор `task`, как и у записей дела задачи (TRK#100). Форму
    проверяет домен (`build_project_entry`), существование ссылок — здесь, тем же
    `_check_refs`, что у задачи: ссылка `TRK#7` из дела задачи и `TRK-42#3` из дела
    проекта проверяются одним кодом.

    Решение или заметка с `supersedes` заменяет названные записи своего типа в своём деле
    — проекта или области, механика одна (TRK#89; TRK#48; TRK#57, раздел 5).
    Что они есть, того же типа и ещё действуют, проверяется под очередью изменений,
    занятой до проверок: иначе две одновременные записи заменили бы одну и ту же, и у неё
    оказалось бы два преемника. Заморозка архива — тем же первым шагом, чтобы архив назвал
    отказ раньше правил замены.
    """
    draft = build_project_entry(
        owner_name(project),
        type=type,
        title=title,
        body=body,
        refs=refs,
        supersedes=supersedes,
    )
    if isinstance(project, Area):
        await freeze.lock_unfrozen(session, area=project)
    else:
        await freeze.lock_unfrozen(session, project=project)
    problems = FieldProblems()
    await _check_refs(session, project, draft, problems)
    problems.raise_as(EntryFieldsInvalidError, key=owner_name(project))
    file_ids = await _attachments(session, files, key=owner_name(project))
    await decisions_service.check_superseded(
        session, project, draft.type, superseded_numbers(draft.payload)
    )
    return await _append(
        session,
        project,
        actor=actor,
        type=draft.type,
        title=draft.title,
        body=draft.body,
        payload=draft.payload,
        refs=draft.refs,
        file_ids=file_ids,
    )


async def list_project_entries(
    session: AsyncSession,
    project: CaseOwner,
    *,
    actor: Actor,
    nos: Sequence[int] | None = None,
    types: Sequence[EntryType] | None = None,
    attribute: str | None = None,
    text: str | None = None,
    in_force: bool | None = None,
    after_no: int | None = None,
    since: datetime | None = None,
    newest: bool = False,
    limit: int | None = None,
    cursor: str | None = None,
) -> CasePage:
    """Записи дела проекта или области страницами в порядке `no` — те же фильтры, что
    у задачи, и `attribute`: история одного атрибута по имени, без учёта регистра
    (TRK#85). `text` — подстрока заголовка или тела без учёта регистра (TRK#48,
    раздел 3): поиск знания по делу, опись которого записей знания не несёт.

    У решения и заметки — статус и прямой преемник (TRK#48, раздел 2), в деле проекта и в
    деле области одинаково (TRK#57, раздел 5). `in_force` отбирает по статусу: `True` —
    действующие решения и заметки, `False` — заменённые, `None` — без условия;
    складывается с остальными фильтрами по «и». Записи без статуса — другие типы — не
    попадают ни под `True`, ни под `False`. Статусы считаются одним запросом на дело и
    только тогда, когда они нужны: для отбора или для решения и заметки на странице.
    """
    repository = EntryRepository(session)
    standings = None
    exclude_nos: frozenset[int] = frozenset()
    if in_force is not None:
        standings = await decisions_service.case_standings(session, project)
        if in_force:
            types = sorted(
                REPLACEABLE_ENTRY_TYPES
                if types is None
                else REPLACEABLE_ENTRY_TYPES.intersection(types)
            )
            exclude_nos = standings.not_in_force
        else:
            nos = sorted(
                standings.not_in_force if nos is None else standings.not_in_force & set(nos)
            )
    page = await (
        repository.list_area_page if isinstance(project, Area) else repository.list_project_page
    )(
        project.id,
        nos=nos,
        types=types,
        attribute=attribute,
        text=text,
        exclude_nos=exclude_nos,
        after_no=after_no,
        since=since,
        newest=newest,
        limit=limit,
        cursor=cursor,
    )
    replaceable = [entry for entry in page.items if entry.type in REPLACEABLE_ENTRY_TYPES]
    if standings is None and replaceable:
        standings = await decisions_service.case_standings(session, project)
    await closed_refs.mask_entries(session, page.items, actor.project_access)
    return CasePage(
        items=page.items,
        next_cursor=page.next_cursor,
        standings={}
        if standings is None
        else {entry.no: standings.of_number(entry.no) for entry in replaceable},
    )


async def read_project_entry(
    session: AsyncSession, project: CaseOwner, no: int, *, actor: Actor
) -> Entry:
    """Одна запись дела проекта или области по номеру — адрес из ссылки `TRK#7` или
    `TRK/promotion#3`. Статус решения или заметки — `decisions.standing_of`."""
    repository = EntryRepository(session)
    entry = (
        await repository.get_by_area_no(project.id, no)
        if isinstance(project, Area)
        else await repository.get_by_project_no(project.id, no)
    )
    if entry is None:
        raise EntryNotFoundError(details={"key": owner_name(project), "no": no})
    await closed_refs.mask_entries(session, [entry], actor.project_access)
    return entry


async def project_case_index(
    session: AsyncSession, project: CaseOwner, *, actor: Actor
) -> list[EntryHeading]:
    """Опись дела проекта или области: заголовки без тел. Вердиктов в этих делах нет,
    и помечать устаревшие незачем — опись отдаётся как есть.

    В описи нет решений и заметок: чтение проекта и области несёт действующие отдельными
    списками и число всех по типам (`decisions.case_knowledge`, решение TRK#48, раздел 3;
    у области — та же форма, TRK#57, раздел 6). Правило формы одно: из описи уходит то,
    что стоит в списках действующих или заменено."""
    repository = EntryRepository(session)
    headings = (
        await repository.area_headings(project.id)
        if isinstance(project, Area)
        else await repository.project_headings(project.id)
    )
    return await closed_refs.mask_headings(session, headings, actor.project_access)


async def record_project_created(
    session: AsyncSession, project: CaseOwner, *, actor: Actor
) -> Entry:
    """Первая страница дела нового проекта или области. Нагрузки нет — карточка и есть
    содержание.

    Проектам, заведённым до появления дела, эта запись задним числом не подшивается:
    их первая запись — перенос длинного описания (TRK-158), и номер 1 держится за ним.
    """
    return await _append(
        session,
        project,
        actor=actor,
        type=EntryType.CREATED,
        title=f"{_owner_word(project)} created",
    )


async def record_project_field_changed(
    session: AsyncSession,
    project: CaseOwner,
    *,
    actor: Actor,
    field: TaskField,
    before: str,
    after: str,
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Правка карточки проекта или области: название или описание, «было / стало»
    целиком.

    Тот же тип и та же нагрузка, что у правки обвязки задачи (TRK#132):
    `field`, `before`, `after`. Имя поля берётся из `TaskField`: значения `title` и
    `description` у карточки проекта те же, и опись с фактами (`FieldChangedFacts`)
    читает их одним перечислением, а не двумя с совпадающими строками.
    """
    return await _append(
        session,
        project,
        actor=actor,
        type=EntryType.FIELD_CHANGED,
        title=f"Field changed: {field.value}",
        payload={"field": field.value, "before": before, "after": after},
        action_id=action_id,
    )


async def record_attribute_created(
    session: AsyncSession,
    project: CaseOwner,
    *,
    actor: Actor,
    name: str,
    after: str,
    reason: str | None,
) -> Entry:
    """Атрибут заведён: имя, значение и причина, если её назвали (TRK#85)."""
    return await _append(
        session,
        project,
        actor=actor,
        type=EntryType.ATTRIBUTE_CREATED,
        title=f"Attribute created: {name}",
        payload={"name": name, "after": after, "reason": reason},
    )


async def record_attribute_changed(
    session: AsyncSession,
    project: CaseOwner,
    *,
    actor: Actor,
    name: str,
    before: str,
    after: str,
    reason: str,
) -> Entry:
    """Значение атрибута изменено: «было / стало» целиком и обязательная причина."""
    return await _append(
        session,
        project,
        actor=actor,
        type=EntryType.ATTRIBUTE_CHANGED,
        title=f"Attribute changed: {name}",
        payload={"name": name, "before": before, "after": after, "reason": reason},
    )


async def record_attribute_removed(
    session: AsyncSession,
    project: CaseOwner,
    *,
    actor: Actor,
    name: str,
    before: str,
    reason: str,
) -> Entry:
    """Атрибут снят: последнее значение и обязательная причина. Строки больше нет —
    эта запись и есть всё, что о нём остаётся."""
    return await _append(
        session,
        project,
        actor=actor,
        type=EntryType.ATTRIBUTE_REMOVED,
        title=f"Attribute removed: {name}",
        payload={"name": name, "before": before, "reason": reason},
    )


async def record_decision_review(
    session: AsyncSession,
    owner: CaseOwner,
    *,
    actor: Actor,
    no: int,
    outcome: str,
    reason: str,
) -> Entry:
    """Человек проверил решение дела: исход и причина (TRK-755).

    Заголовок — фраза с адресом решения, `refs` называет его же. Подшивает сценарий
    проверки (`decisions.review_decision`) после всех своих проверок.
    """
    ref = format_entry_ref(owner_name(owner), no)
    return await _append(
        session,
        owner,
        actor=actor,
        type=EntryType.DECISION_REVIEW,
        title=f"Decision {ref} {outcome}",
        body=reason,
        payload={"decision": no, "outcome": outcome},
        refs=[ref],
    )


async def record_archived(
    session: AsyncSession, project: CaseOwner, *, actor: Actor, reason: str
) -> Entry:
    """Проект или область архивированы: причина — в записи `archived` их дела
    (TRK#97, TRK#57)."""
    return await _append(
        session,
        project,
        actor=actor,
        type=EntryType.ARCHIVED,
        title=f"{_owner_word(project)} archived",
        payload={"reason": reason},
    )


async def record_restored(
    session: AsyncSession, project: CaseOwner, *, actor: Actor, reason: str
) -> Entry:
    """Проект или область восстановлены из архива: причина — в записи `restored`."""
    return await _append(
        session,
        project,
        actor=actor,
        type=EntryType.RESTORED,
        title=f"{_owner_word(project)} restored",
        payload={"reason": reason},
    )


# --- Дело обсуждения ------------------------------------------------------------------


async def append_discussion_entry(
    session: AsyncSession,
    discussion: Discussion,
    *,
    actor: Actor,
    type: Any,
    title: Any = None,
    body: Any = "",
    payload: dict[str, Any] | None = None,
    refs: Any = (),
    files: Any = (),
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Подшивает запись в дело обсуждения: вопрос, ответ, заметку или итог (`TRK#51`, п. 2).

    Форму проверяет `build_entry` с контекстом обсуждения: набор типов свой, у вопроса нет
    `blocking`, у итога три непустые части. Дальше — как у задачи: очередь изменений и
    заморозка первым шагом (архив проекта, затем закрытое обсуждение —
    `discussion_closed`), потом проверки по базе — адресаты, номер вопроса **в этом**
    обсуждении, ссылки — и подшивка.
    """
    draft = build_entry(
        EntryContext(task_key=discussion.address, checks=(), discussion=True),
        type=type,
        title=title,
        body=body,
        payload=payload,
        refs=refs,
    )
    await freeze.lock_unfrozen(session, discussion=discussion)
    problems = FieldProblems()
    await _check_addressees(session, draft, problems)
    await _check_relayed_from(session, draft, actor, problems)
    await _check_discussion_question_no(session, discussion, draft, problems)
    await _check_refs(session, discussion, draft, problems)
    problems.raise_as(EntryFieldsInvalidError, key=discussion.address)
    file_ids = await _attachments(session, files, key=discussion.address)
    return await _append(
        session,
        discussion,
        actor=actor,
        type=draft.type,
        title=draft.title,
        body=draft.body,
        payload=draft.payload,
        refs=draft.refs,
        file_ids=file_ids,
        action_id=action_id,
    )


async def add_conclusion(
    session: AsyncSession,
    discussion: Discussion,
    *,
    actor: Actor,
    decided: Any,
    superseded: Any,
    open: Any,
    body: Any = "",
    refs: Any = (),
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Итог обсуждения: что решено, что заменено, что открыто. Последний главнее.

    Заголовка не принимает: он выводится из первой строки «решено», как у сводки из `done`.
    """
    parts = {"decided": decided, "superseded": superseded, "open": open}
    assert tuple(parts) == CONCLUSION_PARTS  # одна форма частей на домен и на вызов
    return await append_discussion_entry(
        session,
        discussion,
        actor=actor,
        type=EntryType.CONCLUSION,
        body=body,
        payload=parts,
        refs=refs,
        action_id=action_id,
    )


async def ask_in_discussion(
    session: AsyncSession,
    discussion: Discussion,
    *,
    actor: Actor,
    addressees: Any,
    title: Any,
    body: Any = "",
    options: Any = None,
    refs: Any = (),
    files: Any = (),
) -> Entry:
    """Вопрос участникам в существующем обсуждении (`TRK#51`, п. 6).

    Признака `blocking` нет: любой вопрос обсуждения держит привязанные задачи, и в
    нагрузку его кладёт домен. `options` — необязательные варианты ответа (TRK-718).
    Первый вопрос по задаче заводит обсуждение сам — `discussions.ask_about_task`.
    """
    return await append_discussion_entry(
        session,
        discussion,
        actor=actor,
        type=EntryType.QUESTION,
        title=title,
        body=body,
        payload={"addressees": addressees, "options": options},
        refs=refs,
        files=files,
    )


async def answer_in_discussion(
    session: AsyncSession,
    discussion: Discussion,
    *,
    actor: Actor,
    question_no: Any,
    body: Any = "",
    outcome: Any = None,
    replaced_by: Any = None,
    relayed_from: Any = None,
    choice: Any = None,
    refs: Any = (),
    files: Any = (),
) -> Entry:
    """Ответ на вопрос **этого** обсуждения, его снятие или замена — правила те же, что у
    ответа в деле задачи (`answer`), номер вопроса ищется в деле обсуждения."""
    return await append_discussion_entry(
        session,
        discussion,
        actor=actor,
        type=EntryType.ANSWER,
        body=body,
        payload={
            "question_no": question_no,
            "outcome": outcome,
            "replaced_by": replaced_by,
            "relayed_from": relayed_from,
            "choice": choice,
        },
        refs=refs,
        files=files,
    )


async def add_discussion_entry(
    session: AsyncSession,
    discussion: Discussion,
    *,
    actor: Actor,
    type: Any,
    title: Any,
    body: Any = "",
    refs: Any = (),
    files: Any = (),
    supersedes: Any = None,
) -> Entry:
    """Запись без нагрузки в дело обсуждения по его адресу — путь `add_project_entry`.

    Из типов дела проекта у обсуждения есть только `note`: остальные домен отвергает
    списком допустимых (`entry_fields_invalid`, `not_allowed`). Непустой `supersedes`
    отвергается тем же кодом: механики замены у обсуждения нет, она есть только в делах
    проекта и области (решение TRK#57, раздел 5), и `allowed_in` называет оба.
    """
    if supersedes:
        problems = FieldProblems()
        problems.add(SUPERSEDES_FIELD, "not_allowed", allowed_in=["project_case", "area_case"])
        problems.raise_as(EntryFieldsInvalidError, key=discussion.address)
    return await append_discussion_entry(
        session, discussion, actor=actor, type=type, title=title, body=body, refs=refs, files=files
    )


async def latest_area_entry_no(session: AsyncSession, area: Area) -> int:
    """Номер последней записи дела области — двойник `latest_entry_no` у задачи: годится
    сразу после подшивки связи области, в той же транзакции под очередью изменений."""
    no = await EntryRepository(session).latest_area_no(area.id)
    assert no is not None  # у любой области есть хотя бы `created`
    return no


async def latest_discussion_entry_no(session: AsyncSession, discussion: Discussion) -> int:
    """Номер последней записи дела обсуждения — двойник `latest_entry_no` у задачи: годится
    сразу после подшивки, в той же транзакции под очередью изменений."""
    no = await EntryRepository(session).latest_discussion_no(discussion.id)
    assert no is not None  # у любого обсуждения есть хотя бы `created`
    return no


async def list_discussion_entries(
    session: AsyncSession,
    discussion: Discussion,
    *,
    actor: Actor,
    nos: Sequence[int] | None = None,
    types: Sequence[EntryType] | None = None,
    attribute: str | None = None,
    text: str | None = None,
    in_force: bool | None = None,
    after_no: int | None = None,
    since: datetime | None = None,
    newest: bool = False,
    limit: int | None = None,
    cursor: str | None = None,
) -> Page[Entry]:
    """Записи дела обсуждения страницами в порядке `no` — те же фильтры, что у дела
    области: `text` ищет подстроку, а `attribute` и `in_force` у обсуждения не находят
    ничего — атрибутов и записей со статусом в его деле нет."""
    if in_force is not None:
        return Page(items=[], next_cursor=None)
    return await EntryRepository(session).list_discussion_page(
        discussion.id,
        nos=nos,
        types=types,
        attribute=attribute,
        text=text,
        after_no=after_no,
        since=since,
        newest=newest,
        limit=limit,
        cursor=cursor,
    )


async def read_discussion_entry(
    session: AsyncSession, discussion: Discussion, no: int, *, actor: Actor
) -> Entry:
    """Одна запись дела обсуждения по номеру — адрес из ссылки `TRK~7#3`."""
    entry = await EntryRepository(session).get_by_discussion_no(discussion.id, no)
    if entry is None:
        raise EntryNotFoundError(details={"key": discussion.address, "no": no})
    return entry


async def last_conclusion(
    session: AsyncSession, discussion: Discussion, *, actor: Actor
) -> Entry | None:
    """Последний итог обсуждения целиком — его показывают сверху (`TRK#51`, п. 8)."""
    return await EntryRepository(session).last_conclusion(discussion.id)


async def discussion_open_question_nos(session: AsyncSession, discussion: Discussion) -> list[int]:
    """Номера вопросов обсуждения без ответа — факт закрытия, под очередью изменений."""
    questions = await EntryRepository(session).discussion_open_questions(discussion.id)
    return [question.no for question in questions]


async def record_discussion_created(
    session: AsyncSession,
    discussion: Discussion,
    *,
    actor: Actor,
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Первая страница дела обсуждения: заведено. Нагрузки нет — карточка и есть содержание."""
    return await _append(
        session,
        discussion,
        actor=actor,
        type=EntryType.CREATED,
        title="Discussion created",
        action_id=action_id,
    )


async def record_attachment(
    session: AsyncSession,
    owner: Task | Discussion,
    *,
    actor: Actor,
    attached: bool,
    task_key: str,
    discussion: str,
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Привязка задачи к обсуждению или её снятие — в дело **этой** стороны.

    Один сценарий подшивает две такие записи, в дело задачи и в дело обсуждения, с одним
    `action_id`, как `link_added` у связей: событие обеих сторон, и дыра в одном деле
    означала бы, что преемник не узнает, почему задача ждёт. Нагрузка одна на обе стороны —
    ключ задачи и адрес обсуждения; заголовок называет другую сторону.
    """
    verb = "attached" if attached else "detached"
    if isinstance(owner, Task):
        preposition = "to" if attached else "from"
        title = f"{verb.capitalize()} {preposition} discussion {discussion}"
    else:
        title = f"Task {verb}: {task_key}"
    return await _append(
        session,
        owner,
        actor=actor,
        type=EntryType.ATTACHED if attached else EntryType.DETACHED,
        title=title,
        payload={"task": task_key, "discussion": discussion},
        action_id=action_id,
    )


async def record_discussion_closed(
    session: AsyncSession,
    discussion: Discussion,
    *,
    actor: Actor,
    conclusion_no: int,
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Обсуждение закрыто: служебная запись после итога, с которым закрыто, одним действием.

    Подшивается, пока статус ещё `open`, — после неё сценарий закрытия ставит `closed`, и
    дальше дело заморожено (`app/services/freeze.py`).
    """
    return await _append(
        session,
        discussion,
        actor=actor,
        type=EntryType.CLOSED,
        title="Discussion closed",
        payload={"conclusion_no": conclusion_no},
        action_id=action_id,
    )


# --- Служебные записи -----------------------------------------------------------------
#
# Прав здесь не проверяют: это не точки входа, а продолжение сценария, который права уже
# проверил. Заголовки — на английском: служебный слой, а не пользовательские данные.


async def record_created(
    session: AsyncSession, task: Task, *, actor: Actor, action_id: uuid.UUID | None = None
) -> Entry:
    """Первая страница дела: задача заведена. Нагрузки нет — карточка и есть содержание."""
    return await _append(
        session,
        task,
        actor=actor,
        type=EntryType.CREATED,
        title="Task created",
        action_id=action_id,
    )


async def record_status_changed(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    from_status: TaskStatus,
    to_status: TaskStatus,
    reason: str | None,
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Переход статуса с причиной, если она была: по ней преемник понимает откат.

    Нагрузка этой записи — не только история: по `payload.to` считается последний вход
    в `in_progress` — граница, от которой проверки перехода ищут и сводку, и вердикты
    этого захода. Менять её имена нельзя, не поправив
    `EntryRepository.last_entry_into_status`.
    """
    return await _append(
        session,
        task,
        actor=actor,
        type=EntryType.STATUS_CHANGED,
        title=f"Status changed: {from_status.value} -> {to_status.value}",
        payload={"from": from_status.value, "to": to_status.value, "reason": reason},
        action_id=action_id,
    )


async def record_section_changed(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    field: TaskField,
    before: Any,
    after: Any,
    check_no: int | None = None,
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Правка названия, описания или раздела в `backlog`: «было / стало» целиком.

    Целиком, а не разницей: преемник читает запись, а не собирает текст из патчей, и
    тела разделов ограничены потолком, при котором копия не страшна.

    `check_no` заполнен у точечной правки проверки, и тогда «целиком» — это тексты самой
    проверки, а не всего списка. Он же попадает в заголовок и в опись: «раздел `checks`
    изменён» не говорит читающему, какой из вердиктов после этого перестал относиться к
    делу, а номер — говорит.
    """
    named = field.value if check_no is None else f"{field.value}[{check_no}]"
    payload: dict[str, Any] = {"field": field.value, "before": before, "after": after}
    if check_no is not None:
        # Только у точечной правки: `check_no: null` у правки названия или цели был бы
        # полем без смысла в каждой второй записи дела, и стоил бы места в каждой.
        payload["check_no"] = check_no
    return await _append(
        session,
        task,
        actor=actor,
        type=EntryType.SECTION_CHANGED,
        title=f"Section changed: {named}",
        payload=payload,
        action_id=action_id,
    )


async def record_field_changed(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    field: TaskField,
    before: Any,
    after: Any,
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Правка обвязки задачи: то, что меняется в любом незакрытом статусе.

    Сегодня это `priority`, `area`, `not_before` и `decisions`; у `not_before` «было» и
    «стало» — моменты строкой в UTC, у `decisions` — списки ссылок
    (TRK#132). Отдельно от `section_changed` не ради симметрии:
    тот про задание — договор с агентом, неизменяемый от `open` и дальше, — а это
    обвязка, которую перекладывают когда угодно. Один тип на оба означал бы «section»
    у приоритета.

    Запись нужна не делу, а ленте: изменение, не оставившее записи, не доходит до
    открытого экрана вовсе (TRK#152). Читателю дела она стоит одной строки:
    служебные записи сжимаются в ленте и не входят в `last_entry_at`.
    """
    return await _append(
        session,
        task,
        actor=actor,
        type=EntryType.FIELD_CHANGED,
        title=f"Field changed: {field.value}",
        payload={"field": field.value, "before": before, "after": after},
        action_id=action_id,
    )


async def record_assignee_changed(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    before: str | None,
    after: str | None,
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Смена исполнителя — единственная правка обвязки, которая подшивается в дело."""
    return await _append(
        session,
        task,
        actor=actor,
        type=EntryType.ASSIGNEE_CHANGED,
        title=f"Assignee changed: {before or 'nobody'} -> {after or 'nobody'}",
        payload={"before": before, "after": after},
        action_id=action_id,
    )


async def record_link_change(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    added: bool,
    kind: LinkKind,
    other_key: str,
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Появление или снятие связи — в дело **этой** стороны, её собственным видом связи.

    Один сценарий подшивает две такие записи, по одной в каждую задачу: связь — событие
    обеих, и дыра в деле одной из них означала бы, что преемник не узнает, откуда взялся
    его блокер. Вид связи у записей поэтому разный: у `A` — `blocks`, у `B` —
    `blocked_by`; ключ в `other` — всегда ключ **другой** стороны.

    Порядок двух вызовов важен и задаётся вызывающим: `allocate_no` держит строку задачи
    до конца транзакции, и две подшивки в разном порядке взаимно заблокировались бы
    (`TRK/links#5`). Обе стороны одной связи делят один `action_id`, который
    вызывающий (`_record_on_both_sides`) генерирует один раз и передаёт в оба вызова.
    """
    action = "added" if added else "removed"
    return await _append(
        session,
        task,
        actor=actor,
        type=EntryType.LINK_ADDED if added else EntryType.LINK_REMOVED,
        # Заголовок называет роль другой стороны фразой (TRK-135); вид в `payload` —
        # по-прежнему роль своей задачи, как в `links` карточки.
        title=f"Link {action}: {other_side_phrase(kind, other_key)}",
        payload={"kind": kind.value, "other": other_key},
        action_id=action_id,
    )


async def record_area_link_change(
    session: AsyncSession,
    area: Area,
    *,
    actor: Actor,
    added: bool,
    kind: AreaLinkKind,
    other_address: str,
    reason: str,
    action_id: uuid.UUID,
) -> Entry:
    """Появление или снятие связи области — в дело **этой** области, её видом связи.

    Как `record_link_change` у задач: одно событие, две записи, по одной в дело каждой
    области, с общим `action_id` и в порядке адресов (`TRK/links#5`). В деле источника
    вид `see_also`, в деле цели `see_also_from`; `other` — адрес другой стороны, причина
    в обеих. `link_removed` архив пропускает (`freeze.UNFROZEN_ENTRY_TYPES`), `link_added`
    в архивную область не ложится.
    """
    action = "added" if added else "removed"
    return await _append(
        session,
        area,
        actor=actor,
        type=EntryType.LINK_ADDED if added else EntryType.LINK_REMOVED,
        title=f"Link {action}: {see_also_phrase(kind, other_address)}",
        payload={"kind": kind.value, "other": other_address, "reason": reason},
        action_id=action_id,
    )


async def record_moved(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    from_project: str,
    to_project: str,
    from_key: str,
    to_key: str,
    reason: str,
) -> Entry:
    """Перенос в другой проект: откуда, куда, прежний и новый ключ, причина (TRK#113).

    Только в дело самой задачи: в дела проектов запись не пишется (`TRK-171#9`, п. 7).
    Подшивается после записи задачи, то есть уже в деле задачи с новым ключом — номер
    записи внутри задачи от переноса не зависит.
    """
    return await _append(
        session,
        task,
        actor=actor,
        type=EntryType.MOVED,
        title=f"Moved: {from_key} -> {to_key}",
        payload={
            "from_project": from_project,
            "to_project": to_project,
            "from_key": from_key,
            "to_key": to_key,
            "reason": reason,
        },
    )


# --- Внутреннее -----------------------------------------------------------------------


async def _ensure_warning_acceptable(session: AsyncSession, task: Task, *, actor: Actor) -> None:
    """`acceptance` принимается, только если у задачи есть открытое предупреждение и
    принимает не тот, кто её закрыл (решение TRK-561#11).

    Отказы — конфликты состояния, а не формы записи: та же запись пройдёт в другой
    задаче или от другой подписи. Читается под очередью изменений, которую
    `append_entry` занял до проверок, — два одновременных принятия не подошьются оба
    поверх одного предупреждения.
    """
    repository = EntryRepository(session)
    warning = await repository.latest_warning(task.id)
    details: dict[str, Any] = {"key": task.key}
    if warning is None:
        raise WarningNotOpenError(details=details)
    details["warning_no"] = warning.no
    reaction = await repository.first_warning_reaction(task.id, after_no=warning.no)
    if reaction is not None:
        raise WarningNotOpenError(details={**details, "reaction_no": reaction})
    if warning.created_by_signature == actor.author.signature:
        raise AcceptanceByCloserError(details={**details, "signature": actor.author.signature})


async def _ensure_targets_exist(
    session: AsyncSession, task: Task, draft: EntryDraft, *, actor: Actor
) -> None:
    """Проверки, которым нужна база: адресаты, ссылки, номер вопроса.

    Все замечания собираются вместе и уезжают одним ответом — по тому же правилу, что и
    замечания к форме: агент чинит запрос за одну попытку.
    """
    problems = FieldProblems()
    await _check_addressees(session, draft, problems)
    await _check_relayed_from(session, draft, actor, problems)
    await _check_question_no(session, task, draft, problems)
    await _check_remark_no(session, task, draft, problems)
    await _check_continuation(session, draft, problems)
    await _check_refs(session, task, draft, problems)
    await _check_draft_address(session, task, draft, problems)
    problems.raise_as(EntryFieldsInvalidError, key=task.key)


async def _check_draft_address(
    session: AsyncSession, task: Task, draft: EntryDraft, problems: FieldProblems
) -> None:
    """Адрес подъёма называет проект задачи или его неархивную область (решение TRK#57,
    раздел 8).

    Причины отказа: `not_the_task_project` — проект не тот (в том числе область чужого
    проекта), `unknown_area` — такой области у проекта нет, `area_archived` — область в
    архиве и подъёма в её замороженное дело не примет. Каждая несёт `allowed`: ключ
    проекта задачи и адреса его неархивных областей, — агент исправляет адрес за одну
    попытку. Форму адреса домен уже проверил.
    """
    address = draft_address(draft.type, draft.payload)
    if address is None:
        return
    project = task.project
    if address == project.key:
        return
    areas = AreaRepository(session)
    allowed = [project.key, *(area.address for area in await areas.list_for_project(project.id))]
    found = parse_area_address(address) if is_area_address(address) else None
    if found is None or found.project_key != project.key:
        problems.add(
            DRAFT_FIELD, "not_the_task_project", project=project.key, allowed=allowed, got=address
        )
        return
    area = await areas.get(project.id, found.key)
    if area is None:
        problems.add(DRAFT_FIELD, "unknown_area", allowed=allowed, got=address)
    elif area.archived_at is not None:
        problems.add(DRAFT_FIELD, "area_archived", allowed=allowed, got=address)


async def _check_addressees(
    session: AsyncSession, draft: EntryDraft, problems: FieldProblems
) -> None:
    """Адресовать можно только участника реестра (TRK#145).

    Временных агентов адресовать нельзя намеренно: у них нет строки в реестре, и
    доставки вопросов в трекере всё равно нет — агент с вопросом собирает контекст сам.
    """
    addressees: list[str] = draft.payload.get("addressees", [])
    if not addressees:
        return
    known = await ParticipantRepository(session).existing_names(addressees)
    for name in addressees:
        if name not in known:
            problems.add("addressees", "unknown_participant", name=name)


async def _check_relayed_from(
    session: AsyncSession, draft: EntryDraft, actor: Actor, problems: FieldProblems
) -> None:
    """«Со слов» называет человека из реестра, а подшивает не человек (TRK-711).

    Пометка нужна, чтобы читатель дела отличил слова человека, перенесённые агентом из
    чата, от ответа самого агента: человек, отвечающий в интерфейсе, говорит за себя, и
    такая пометка у его ответа была бы ложью. Форму (строка, исход `answered`) проверил
    домен; здесь — что имя есть в реестре и что участник — человек.
    """
    name = draft.payload.get("relayed_from") if draft.type is EntryType.ANSWER else None
    if name is None:
        return
    if actor.author.kind is AuthorKind.HUMAN:
        problems.add("relayed_from", "author_is_human", signature=actor.author.signature)
    participant = await ParticipantRepository(session).get_by_name(name)
    if participant is None:
        problems.add("relayed_from", "unknown_participant", name=name)
    elif participant.kind is not ParticipantKind.HUMAN:
        problems.add("relayed_from", "not_a_human", name=name, kind=participant.kind.value)


async def _check_question_no(
    session: AsyncSession, task: Task, draft: EntryDraft, problems: FieldProblems
) -> None:
    """`question_no` указывает на запись `question` **этой** задачи.

    Проверяются оба условия сразу: запись другой задачи сюда не попадёт по построению
    (номер ищется в этой), а запись не того типа — вполне, и ответ на сводку сделал бы
    вопрос закрытым неизвестно чем.

    У снятия и замены (`CLOSING_WITHOUT_ANSWER`) — ещё два правила. Вопрос ещё без
    ответа: снять отвеченный нельзя, иначе в деле остался бы ответ без вопроса
    (TRK-549#14). Читается это под очередью изменений, которую `append_entry` занял до
    проверок, — одновременный ответ встанет за снятием и подошьётся дополнением, а не
    первым. И `replaced_by` указывает на вопрос этой задачи — тем же правилом, что
    `question_no`.
    """
    if draft.type is not EntryType.ANSWER:
        return
    repository = EntryRepository(session)
    question_no = draft.payload["question_no"]
    question = await repository.get_by_no(task.id, question_no)
    if question is None:
        problems.add("question_no", "unknown_entry", key=task.key, no=question_no)
    elif question.type is not EntryType.QUESTION:
        problems.add(
            "question_no",
            "not_a_question",
            key=task.key,
            no=question_no,
            got=question.type.value,
        )
    elif answer_outcome(draft.payload) in CLOSING_WITHOUT_ANSWER:
        answered_by = await repository.first_answer_no(task.id, question_no)
        if answered_by is not None:
            problems.add(
                "question_no",
                "already_answered",
                key=task.key,
                no=question_no,
                answer_no=answered_by,
            )
    if question is not None and question.type is EntryType.QUESTION:
        _check_choice(draft, question, problems)

    replaced_by = draft.payload.get("replaced_by")
    if replaced_by is None:
        return
    replacement = await repository.get_by_no(task.id, replaced_by)
    if replacement is None:
        problems.add("replaced_by", "unknown_entry", key=task.key, no=replaced_by)
    elif replacement.type is not EntryType.QUESTION:
        problems.add(
            "replaced_by",
            "not_a_question",
            key=task.key,
            no=replaced_by,
            got=replacement.type.value,
        )


def _check_choice(draft: EntryDraft, question: Entry, problems: FieldProblems) -> None:
    """`choice` ответа — метка одного из вариантов вопроса (TRK-718).

    Вопрос без вариантов выбора не принимает вовсе: метке не с чем сравниться, и ответ с
    ней был бы данными, которых никто не предлагал. Метка сравнивается точно, как её
    прислал вопрос: домен убрал из обеих только крайние пробелы.
    """
    choice = draft.payload.get("choice")
    if choice is None:
        return
    options = question.payload.get("options") or []
    labels = [option["label"] for option in options]
    if not labels:
        problems.add("choice", "question_has_no_options", no=question.no)
    elif choice not in labels:
        problems.add("choice", "not_an_option", no=question.no, got=choice, allowed=labels)


async def _check_discussion_question_no(
    session: AsyncSession, discussion: Discussion, draft: EntryDraft, problems: FieldProblems
) -> None:
    """`question_no` и `replaced_by` ответа указывают на вопросы **этого** обсуждения.

    Те же правила, что у ответа в деле задачи (`_check_question_no`): запись того типа,
    снятие и замена — только у вопроса без ответа. Читается под очередью изменений,
    которую `append_discussion_entry` занял до проверок.
    """
    if draft.type is not EntryType.ANSWER:
        return
    repository = EntryRepository(session)
    address = discussion.address
    question_no = draft.payload["question_no"]
    question = await repository.get_by_discussion_no(discussion.id, question_no)
    if question is None:
        problems.add("question_no", "unknown_entry", key=address, no=question_no)
    elif question.type is not EntryType.QUESTION:
        problems.add(
            "question_no", "not_a_question", key=address, no=question_no, got=question.type.value
        )
    elif answer_outcome(draft.payload) in CLOSING_WITHOUT_ANSWER:
        answered_by = await repository.first_discussion_answer_no(discussion.id, question_no)
        if answered_by is not None:
            problems.add(
                "question_no",
                "already_answered",
                key=address,
                no=question_no,
                answer_no=answered_by,
            )
    if question is not None and question.type is EntryType.QUESTION:
        _check_choice(draft, question, problems)
    replaced_by = draft.payload.get("replaced_by")
    if replaced_by is None:
        return
    replacement = await repository.get_by_discussion_no(discussion.id, replaced_by)
    if replacement is None:
        problems.add("replaced_by", "unknown_entry", key=address, no=replaced_by)
    elif replacement.type is not EntryType.QUESTION:
        problems.add(
            "replaced_by", "not_a_question", key=address, no=replaced_by, got=replacement.type.value
        )


async def _check_remark_no(
    session: AsyncSession, task: Task, draft: EntryDraft, problems: FieldProblems
) -> None:
    """`remark_no` указывает на запись `remark` **этой** задачи — как `question_no` у ответа.

    Тип проверяется наравне с существованием: резолюция по сводке закрыла бы неизвестно
    что, а признак `open_remarks` при этом не сдвинулся бы — расхождение, которое потом
    не объяснить.
    """
    if draft.type is not EntryType.RESOLUTION:
        return
    remark_no = draft.payload["remark_no"]
    remark = await EntryRepository(session).get_by_no(task.id, remark_no)
    if remark is None:
        problems.add("remark_no", "unknown_entry", key=task.key, no=remark_no)
    elif remark.type is not EntryType.REMARK:
        problems.add(
            "remark_no",
            "not_a_remark",
            key=task.key,
            no=remark_no,
            got=remark.type.value,
        )


async def _check_continuation(
    session: AsyncSession, draft: EntryDraft, problems: FieldProblems
) -> None:
    """Задача-продолжение существует. Её статус не проверяется вовсе.

    Работа могла уйти в задачу, которую уже успели закрыть, — резолюция описывает
    прошлое и от чужого статуса не зависит. Отбор `remarks_in_work` этот статус
    учитывает сам, в момент запроса.
    """
    key = continuation_key(draft.payload)
    if draft.type is not EntryType.RESOLUTION or key is None:
        return
    if not await TaskRepository(session).get_by_keys([key]):
        problems.add("task", "unknown_task", key=key)


async def _check_refs(
    session: AsyncSession,
    owner: Task | Project | Area | Discussion,
    draft: EntryDraft,
    problems: FieldProblems,
) -> None:
    """Ссылки на задачи и записи существуют; адреса не проверяются вовсе.

    Задачи собираются в один запрос, записи — по одному запросу на задачу: ссылок в
    записи единицы, и разбор их по задачам дешевле, чем `IN` по парам. Записи проекта
    (`TRK#7`) — так же, по запросу на проект; неизвестный проект — `unknown_project`.
    Записи области (`TRK/promotion#3`) — по запросу на область; неизвестный проект
    — `unknown_project`, неизвестная область — `unknown_area`. Обсуждения (`TRK~7`) и их
    записи (`TRK~7#3`) — по запросу на обсуждение; неизвестное — `unknown_discussion`.
    Владелец подшиваемой записи — задача, проект, область или обсуждение — не влияет ни на
    что: ссылки из любого дела в любое проверяются одинаково.
    """
    task_refs = [ref for ref in draft.tracker_refs if isinstance(ref, TaskRef | EntryRef)]
    project_refs = [ref for ref in draft.tracker_refs if isinstance(ref, ProjectEntryRef)]
    area_refs = [ref for ref in draft.tracker_refs if isinstance(ref, AreaEntryRef)]
    discussion_refs = [
        ref for ref in draft.tracker_refs if isinstance(ref, DiscussionRef | DiscussionEntryRef)
    ]
    entries = EntryRepository(session)

    if task_refs:
        keys = {ref.key for ref in task_refs}
        # Сама задача уже прочитана: запрашивать её второй раз ради ссылки на соседнюю
        # запись значило бы платить лишним запросом за каждый `refs: ["TRK-1#3"]`.
        tasks = {owner.key: owner} if isinstance(owner, Task) else {}
        tasks.update(await TaskRepository(session).get_by_keys(sorted(keys - set(tasks))))
        wanted: dict[str, set[int]] = {}
        for ref in task_refs:
            if ref.key not in tasks:
                problems.add("refs", "unknown_task", ref=_ref_text(ref))
                continue
            # Ссылка на задачу закрытого агенту проекта — запись в закрытый проект (TRK~28#6).
            require_open(session, tasks[ref.key].project)
            if isinstance(ref, EntryRef):
                wanted.setdefault(ref.key, set()).add(ref.no)
        for key, nos in wanted.items():
            existing = await entries.existing_nos(tasks[key].id, sorted(nos))
            for no in sorted(nos - existing):
                problems.add("refs", "unknown_entry", ref=_ref_text(EntryRef(key=key, no=no)))

    if project_refs:
        projects = {owner.key: owner} if isinstance(owner, Project) else {}
        project_wanted: dict[str, set[int]] = {}
        for ref in project_refs:
            project_wanted.setdefault(ref.key, set()).add(ref.no)
        repository = ProjectRepository(session)
        for key, nos in project_wanted.items():
            project = projects.get(key) or await repository.get_by_key(key)
            if project is None:
                for no in sorted(nos):
                    problems.add(
                        "refs", "unknown_project", ref=_ref_text(ProjectEntryRef(key=key, no=no))
                    )
                continue
            require_open(session, project)
            existing = await entries.existing_project_nos(project.id, sorted(nos))
            for no in sorted(nos - existing):
                problems.add(
                    "refs", "unknown_entry", ref=_ref_text(ProjectEntryRef(key=key, no=no))
                )

    if area_refs:
        area_wanted: dict[tuple[str, str], set[int]] = {}
        for ref in area_refs:
            area_wanted.setdefault((ref.project_key, ref.area_key), set()).add(ref.no)
        areas = AreaRepository(session)
        known_projects = ProjectRepository(session)
        for (project_key, area_key), nos in area_wanted.items():
            refs_of = [
                AreaEntryRef(project_key=project_key, area_key=area_key, no=no)
                for no in sorted(nos)
            ]
            area = (
                owner
                if isinstance(owner, Area)
                and (owner.project.key, owner.key) == (project_key, area_key)
                else await areas.get_by_address(project_key, area_key)
            )
            if area is None:
                reason = (
                    "unknown_project"
                    if await known_projects.get_by_key(project_key) is None
                    else "unknown_area"
                )
                for ref in refs_of:
                    problems.add("refs", reason, ref=_ref_text(ref))
                continue
            require_open(session, area.project)
            existing = await entries.existing_area_nos(area.id, sorted(nos))
            for ref in refs_of:
                if ref.no not in existing:
                    problems.add("refs", "unknown_entry", ref=_ref_text(ref))

    if discussion_refs:
        await _check_discussion_refs(session, owner, discussion_refs, problems)


async def _check_discussion_refs(
    session: AsyncSession,
    owner: Task | Project | Area | Discussion,
    refs: Sequence[DiscussionRef | DiscussionEntryRef],
    problems: FieldProblems,
) -> None:
    """Обсуждения и их записи из `refs` существуют — по запросу на обсуждение."""
    wanted: dict[tuple[str, int], list[DiscussionRef | DiscussionEntryRef]] = {}
    for ref in refs:
        wanted.setdefault((ref.project_key, ref.number), []).append(ref)
    discussions = DiscussionRepository(session)
    projects = ProjectRepository(session)
    entries = EntryRepository(session)
    for (project_key, number), named in wanted.items():
        found = (
            owner
            if isinstance(owner, Discussion)
            and (owner.project.key, owner.number) == (project_key, number)
            else await discussions.get_by_address(project_key, number)
        )
        if found is None:
            reason = (
                "unknown_project"
                if await projects.get_by_key(project_key) is None
                else "unknown_discussion"
            )
            for ref in named:
                problems.add("refs", reason, ref=_ref_text(ref))
            continue
        require_open(session, found.project)
        nos = sorted({ref.no for ref in named if isinstance(ref, DiscussionEntryRef)})
        existing = await entries.existing_discussion_nos(found.id, nos)
        for ref in named:
            if isinstance(ref, DiscussionEntryRef) and ref.no not in existing:
                problems.add("refs", "unknown_entry", ref=_ref_text(ref))


def _ref_text(ref: TrackerRef) -> str:
    """Ссылка в каноническом виде — та же строка, что уедет в `refs` записи."""
    if isinstance(ref, EntryRef | ProjectEntryRef | AreaEntryRef | DiscussionEntryRef):
        return format_entry_ref(ref.key, ref.no)
    return ref.key


async def _attachments(session: AsyncSession, files: Any, *, key: str) -> list[uuid.UUID]:
    """Вложения новой записи: форма списка (`entry_fields_invalid`, поле `files`), затем
    существование и неудалённость каждого файла (`file_not_found`, `file_deleted`)."""
    problems = FieldProblems()
    file_ids = files_service.file_ids_problem(problems, files)
    problems.raise_as(EntryFieldsInvalidError, key=key)
    await files_service.require_attachable(session, file_ids)
    return file_ids


async def _append(
    session: AsyncSession,
    owner: Task | Project | Area | Discussion,
    *,
    actor: Actor,
    type: EntryType,
    title: str,
    payload: dict[str, Any] | None = None,
    body: str = "",
    refs: Sequence[str] = (),
    file_ids: Sequence[uuid.UUID] = (),
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Подшивает запись: номер в деле выдаётся под блокировкой строки владельца.

    `file_ids` — уже проверенные вызывающим файлы (`_attachments`): вложения ложатся
    строками `entry_files` сразу за записью, в той же транзакции.

    Владелец — задача, проект, область или обсуждение (TRK#128; решение
    `TRK#51`): одна точка подшивки на все дела, иначе у дела проекта была бы своя очередь,
    своё оповещение и свой порядок `seq`.

    Автор раскладывается по колонкам общей функцией `created_by_columns` и берётся
    только из структуры автора действия — второй раскладки в проекте нет.

    `action_id` — признак одного действия (TRK-118, `app/db/models/entry.py`): не
    передан вызывающим — генерируется здесь и достаётся только этой записи. Пакетная
    подшивка (`apply_task_changes`, `close_task`, `_record_on_both_sides`) передаёт
    сюда одно и то же значение на все свои записи — так оно и не оказалось бы вычислено
    заново на каждой.

    Здесь же, и только здесь, журнал получает две вещи, без которых лента (задача 26)
    неверна, а заморозка архива — свою гарантию. Порядок обязателен и объяснён в самих
    методах:

    1. `lock_changes` — очередь изменений, из-за которой порядок `seq` совпадает с
       порядком фиксации. Берётся **до** блокировки строки владельца: обратный порядок
       даёт взаимную блокировку. Мутирующий сценарий занял её ещё до чтения фактов, но
       повторный захват в той же транзакции законен и ничего не стоит, — а подшивка,
       которая полагалась бы на чужой захват, однажды пришла бы из сценария, где его
       забыли сделать.
    2. Заморозка (`app/services/freeze.py`) — под очередью, до выдачи номера: запись в
       дело архивного проекта или его задачи и в дело закрытого обсуждения отклоняется
       здесь, в какой бы сценарий её ни подал, кроме записей из
       `freeze.UNFROZEN_ENTRY_TYPES`. Это гарантия правила; сценарии спрашивают ту же
       проверку ещё и первым шагом, чтобы заморозка называла отказ раньше их собственных
       правил.
    3. `announce` — оповещение ждущих ленту. После `add`, потому что номер выдаёт база;
       внутри транзакции, потому что доставить его PostgreSQL обязан при фиксации, а не
       раньше строки.
    """
    repository = EntryRepository(session)
    await lock_changes(session)
    if type not in freeze.UNFROZEN_ENTRY_TYPES:
        await freeze.ensure_unfrozen(
            session,
            tasks=(owner,) if isinstance(owner, Task) else (),
            projects=(owner,) if isinstance(owner, Project) else (),
            areas=(owner,) if isinstance(owner, Area) else (),
            discussions=(owner,) if isinstance(owner, Discussion) else (),
        )
    if isinstance(owner, Task):
        no = await repository.allocate_no(owner.id)
        ownership = {"task_id": owner.id}
    elif isinstance(owner, Discussion):
        no = await repository.allocate_discussion_no(owner.id)
        ownership = {"discussion_id": owner.id}
    elif isinstance(owner, Area):
        no = await repository.allocate_area_no(owner.id)
        ownership = {"area_id": owner.id}
    else:
        no = await repository.allocate_project_no(owner.id)
        ownership = {"project_id": owner.id}
    entry = Entry(
        **ownership,
        no=no,
        type=type,
        title=title,
        body=body,
        payload=dict(payload or {}),
        refs=list(refs),
        action_id=action_id if action_id is not None else uuid.uuid4(),
        **created_by_columns(actor.author),
    )
    await repository.add(entry)
    await files_service.attach_files(session, entry, file_ids)
    await journal_wakeup.announce(session, entry.seq)
    return entry


async def record_warning(
    session: AsyncSession,
    task: Task,
    *,
    actor: Actor,
    checks: Sequence[WarningCheck],
    action_id: uuid.UUID | None = None,
) -> Entry:
    """Предупреждение закрытия: задача закрыта с проверками `partial` или `unverifiable`.

    Служебная запись, как `status_changed`: её подшивает само закрытие в своей
    транзакции (`app/services/tasks.py`, `close_task`), выводя её из исходов, которые
    выбрал исполнитель. Автор — тот, кто закрыл, и по нему `acceptance` отличает
    закрывшего (`_ensure_warning_acceptable`).
    """
    return await _append(
        session,
        task,
        actor=actor,
        type=EntryType.WARNING,
        title=warning_title(checks),
        payload={"checks": [item.as_payload() for item in checks]},
        action_id=action_id,
    )


async def incomplete_checks(session: AsyncSession, task: Task) -> list[WarningCheck]:
    """Проверки, чей последний вердикт **этого захода** — `partial` или `unverifiable`.

    Тот же заход, что у `verdict_gaps`: всё после последнего входа в `in_progress`. Без
    такого входа — пусто: тогда и закрытие откажет переходом, и предупреждать не о чем.
    По возрастанию номера проверки — в этом порядке пары лягут в нагрузку `warning`.
    """
    repository = EntryRepository(session)
    entered = await repository.last_entry_into_status(task.id, TaskStatus.IN_PROGRESS)
    if entered is None:
        return []
    outcomes = await repository.last_verdict_outcomes(task.id, after_no=entered)
    return [
        WarningCheck(check_no=check_no, outcome=outcome)
        for check_no, outcome in sorted(outcomes.items())
        if outcome in INCOMPLETE_OUTCOMES
    ]


async def verdict_gaps(session: AsyncSession, task: Task) -> list[CheckGap]:
    """Проверки, у которых в **этом заходе** нет засчитанного вердикта, с причиной.

    Этот заход — всё, что подшито после последнего входа задачи в `in_progress`
    (TRK#116). Вердикты прошлых заходов остаются в деле как история, но в
    валидации не участвуют: после возврата `in_progress → open` работа переделывается, а
    после возврата в `backlog` могут быть переписаны и сами `checks`, и старое `passed`
    относилось бы к другой работе или к другой проверке.

    Причина у каждой проверки своя: `no_verdict` — вердикта после границы нет вовсе,
    `failed` — последний вердикт провальный. Отказ перехода несёт её в `details.checks`:
    по одному номеру проверки читающий не понял бы, что именно не так. `partial` и
    `unverifiable` засчитаны: с ними закрытие подшивает предупреждение
    (`incomplete_checks`), но задачу не держит.

    Записи о входе в `in_progress` нет — значит, и вердиктов этого захода нет, и
    непройденными числятся все проверки. Такое дело испорчено (вход в `in_progress`
    всегда подшивает `status_changed`), и молча считать его успехом нельзя — то же
    правило, что у `has_summary_since`.

    Считается для проверки перехода `in_progress → done` (`app/domain/tasks.py`),
    поэтому живёт здесь, рядом с делом, а не в сценарии задачи: домен в базу не ходит, а
    знание о том, что вердикт — это запись дела, за пределы этого модуля не уезжает.
    """
    repository = EntryRepository(session)
    entered = await repository.last_entry_into_status(task.id, TaskStatus.IN_PROGRESS)
    if entered is None:
        return checks_without_verdict(task.checks)
    outcomes = await repository.last_verdict_outcomes(task.id, after_no=entered)
    gaps: list[CheckGap] = []
    for check_no in range(FIRST_CHECK_NUMBER, FIRST_CHECK_NUMBER + len(task.checks)):
        outcome = outcomes.get(check_no)
        if outcome is VerdictOutcome.PASSED or outcome in INCOMPLETE_OUTCOMES:
            continue
        reason = CheckGapReason.NO_VERDICT if outcome is None else CheckGapReason.FAILED
        gaps.append(CheckGap(check_no=check_no, reason=reason))
    return gaps


async def has_summary_since(session: AsyncSession, task: Task, status: TaskStatus) -> bool:
    """Есть ли сводка, подшитая после последнего входа задачи в этот статус.

    Записи о входе нет — значит, и сводки после неё нет: непосчитанный факт обязан
    запрещать переход, а не пропускать его. Такое состояние означает испорченное дело
    (вход в `in_progress` всегда подшивает `status_changed`), и молча считать его
    успехом нельзя.
    """
    repository = EntryRepository(session)
    entered = await repository.last_entry_into_status(task.id, status)
    if entered is None:
        return False
    return await repository.has_entry_after(task.id, EntryType.SUMMARY, after_no=entered)
