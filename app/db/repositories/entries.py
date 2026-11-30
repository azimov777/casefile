"""Вставки и выборки по записям дела.

Методов правки и удаления здесь нет и не будет: записи неизменяемы
(TRK#127). Ошибочная запись исправляется следующей записью.

## Вопрос открыт, пока на него нет ответа

Отдельной колонки «отвечено» нет: она была бы вторым местом, где живёт правда, и
разошлась бы с делом в первый же откат транзакции. Открытость считается запросом —
«нет записи `answer` с этим `question_no` в той же задаче», — и опирается на частичный
GIN-индекс по нагрузке вопросов (миграция `case entry lookups`).

Замечание устроено так же: открыто, пока в задаче нет `resolution` с его номером
(`_unresolved`). Одна форма на два правила — не совпадение, а требование: две разные
механики «открытости» разошлись бы в первом же крайнем случае.
"""

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Select,
    and_,
    case,
    distinct,
    func,
    null,
    or_,
    select,
    text,
    true,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.db.models.area import Area
from app.db.models.discussion import Discussion, DiscussionTask
from app.db.models.entry import Entry
from app.db.models.project import Project
from app.db.models.task import Task
from app.db.pagination import (
    InvalidCursorError,
    Page,
    decode_sort_cursor,
    encode_sort_cursor,
    resolve_limit,
)
from app.db.project_scope import open_to
from app.db.repositories.discussions import discussion_ids_of_tasks, unanswered_in_discussion
from app.db.repositories.projects import in_active_project
from app.db.sql import ilike_contains
from app.domain.area_links import AreaLinkKind
from app.domain.areas import ADDRESS_SEPARATOR, format_area_address
from app.domain.authors import Author, AuthorKind
from app.domain.case import (
    AGENT_ENTRY_TYPES,
    ATTACHMENT_ENTRY_TYPES,
    ATTRIBUTE_ENTRY_TYPES,
    DRAFT_ENTRY_TYPES,
    DRAFT_FIELD,
    FIRST_ENTRY_NUMBER,
    OUTCOME_WITH_CONTINUATION,
    REPLACEABLE_ENTRY_TYPES,
    WARNING_REACTIONS,
    AnswerFacts,
    AssigneeChangedFacts,
    AttachmentFacts,
    AttributeFacts,
    EntryFacts,
    EntryHeading,
    EntryType,
    FieldChangedFacts,
    LinkFacts,
    MovedFacts,
    NoFacts,
    QuestionFacts,
    QuestionOrder,
    RemarkOutcome,
    ResolutionFacts,
    SectionChangedFacts,
    StatusChangedFacts,
    VerdictFacts,
    VerdictOutcome,
    WarningCheck,
    WarningFacts,
    answer_outcome,
)
from app.domain.discussions import (
    DiscussionStatus,
    format_discussion_address,
    format_discussion_entry_ref,
)
from app.domain.links import LinkKind
from app.domain.project_access import UNRESTRICTED, ProjectAccess
from app.domain.tasks import CLOSED_STATUSES, ENTRY_REF_SEPARATOR, TaskField, TaskStatus


def _in_project_or_active(project_id: uuid.UUID | None) -> ColumnElement[bool]:
    """Отбор «входящей» по проекту: названный — любой, без названия — только живые.

    Вопросы и замечания в задачах архивного проекта во «входящую» не попадают: ответить
    и разобрать их нельзя, пока проект не восстановлен (TRK#101). Скрытие — по
    умолчанию: проект, названный явно, показывается и из архива, как в поиске задач
    (TRK#99).
    """
    if project_id is not None:
        return Task.project_id == project_id
    return in_active_project(Task.project_id)


@dataclass(frozen=True, slots=True)
class DecisionFact:
    """Запись `decision` или `decision_review` дела проекта или области, без тела.

    `owner` — ключ проекта или адрес области, голова ссылки на запись; `area` — адрес
    области или `None` у записи дела проекта; `owner_id` — идентификатор владельца дела.
    """

    id: uuid.UUID
    seq: int
    no: int
    type: EntryType
    title: str
    author: Author
    created_at: datetime
    refs: list[str]
    payload: dict[str, Any]
    owner_id: uuid.UUID
    owner: str
    area: str | None


def _filter_conditions(
    *,
    nos: Sequence[int] | None,
    types: Sequence[EntryType] | None,
    attribute: str | None = None,
    text: str | None = None,
) -> list[ColumnElement[bool]]:
    """Условия отбора записей дела: общие для страницы с телами и страницы описи."""
    conditions: list[ColumnElement[bool]] = []
    if nos is not None:
        conditions.append(Entry.no.in_(list(nos)))
    if types is not None:
        conditions.append(Entry.type.in_(list(types)))
    if attribute is not None:
        conditions.append(Entry.type.in_(ATTRIBUTE_ENTRY_TYPES))
        conditions.append(func.lower(Entry.payload["name"].astext) == attribute.lower())
    if text is not None:
        conditions.append(or_(ilike_contains(Entry.title, text), ilike_contains(Entry.body, text)))
    return conditions


class EntryRepository:
    """Доступ к таблице `entries`: добавить и прочитать."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def allocate_no(self, task_id: uuid.UUID) -> int:
        """Следующий номер записи в задаче — без дыр и без гонок.

        Сначала блокируется строка задачи (`SELECT ... FOR UPDATE`), потом считается
        `max(no) + 1`. Блокировка держится до конца транзакции, поэтому две
        параллельные записи в одну задачу получают разные номера: вторая ждёт коммита
        первой и уже видит её строку. Откатившаяся транзакция ничего не вставила и
        номер не теряет — в отличие от счётчика на задаче, который оставил бы дыру.

        Цена — сериализация записей **в одну задачу** до конца транзакции. Для дела это
        и есть нужное свойство: страницы подшиваются по одной.

        Берётся **после** очереди изменений (`app/db/locks.py`, `lock_changes`), а не
        до неё: обратный порядок двух блокировок даёт взаимную блокировку.
        """
        lock = select(Task.id).where(Task.id == task_id).with_for_update()
        if await self._session.scalar(lock) is None:
            # Строка исчезнуть не может — задачи не удаляются, — но молчаливый `None`
            # превратился бы в запись без задачи.
            raise RuntimeError(f"Task {task_id} disappeared while allocating an entry number")
        return await self._next_no(Entry.task_id == task_id)

    async def allocate_project_no(self, project_id: uuid.UUID) -> int:
        """Следующий номер записи в деле проекта — тем же способом, что у задачи.

        Блокируется строка проекта, а не задачи: номер считается внутри проекта
        (`TRK#7`). Порядок захвата тот же — после очереди изменений (`lock_changes`).
        Строку проекта берёт и `ProjectRepository.allocate_task_number` (создание
        задачи); обе блокировки идут под очередью изменений, поэтому взаимной блокировки
        между ними нет.
        """
        lock = select(Project.id).where(Project.id == project_id).with_for_update()
        if await self._session.scalar(lock) is None:
            raise RuntimeError(f"Project {project_id} disappeared while allocating an entry number")
        return await self._next_no(Entry.project_id == project_id)

    async def allocate_area_no(self, area_id: uuid.UUID) -> int:
        """Следующий номер записи в деле области — тем же способом, что у проекта.

        Блокируется строка области: номер считается внутри неё (`TRK/promotion#3`).
        Порядок захвата тот же — после очереди изменений (`lock_changes`).
        """
        lock = select(Area.id).where(Area.id == area_id).with_for_update()
        if await self._session.scalar(lock) is None:
            raise RuntimeError(f"Area {area_id} disappeared while allocating an entry number")
        return await self._next_no(Entry.area_id == area_id)

    async def allocate_discussion_no(self, discussion_id: uuid.UUID) -> int:
        """Следующий номер записи в деле обсуждения — тем же способом, что у области.

        Блокируется строка обсуждения: номер считается внутри него (`TRK~7#3`). Порядок
        захвата тот же — после очереди изменений (`lock_changes`).
        """
        lock = select(Discussion.id).where(Discussion.id == discussion_id).with_for_update()
        if await self._session.scalar(lock) is None:
            raise RuntimeError(
                f"Discussion {discussion_id} disappeared while allocating an entry number"
            )
        return await self._next_no(Entry.discussion_id == discussion_id)

    async def _next_no(self, owned: ColumnElement[bool]) -> int:
        """`max(no) + 1` среди записей владельца; вызывается под блокировкой его строки."""
        highest = select(func.coalesce(func.max(Entry.no), FIRST_ENTRY_NUMBER - 1)).where(owned)
        return int(await self._session.scalar(highest)) + 1

    async def add(self, entry: Entry) -> Entry:
        """Отправляет INSERT. Номер `no` вызывающий берёт у `allocate_no` заранее.

        Две функции, а не одна с побочным эффектом: номер — часть содержимого записи,
        и его выдача не должна прятаться внутри «добавить».
        """
        self._session.add(entry)
        await self._session.flush()
        return entry

    # --- Чтение записей задачи -------------------------------------------------------

    async def latest_no(self, task_id: uuid.UUID) -> int | None:
        """Номер последней записи задачи, без заголовков и без тел.

        Годится только адресом того, что вызывающий только что сам подшил в **чужое**
        дело, — не наугад: под общей блокировкой изменений (`app/db/locks.py`,
        `lock_changes`) до конца его транзакции никто другой не мог подшить в это дело
        ничего, и последняя запись — та самая. Общий вопрос «что нового в деле с такого
        момента» этот метод не решает: для него есть `after_no` у `list_page` и
        `headings`.
        """
        return await self._session.scalar(
            select(func.max(Entry.no)).where(Entry.task_id == task_id)
        )

    async def latest_discussion_no(self, discussion_id: uuid.UUID) -> int | None:
        """Номер последней записи дела обсуждения — по тому же правилу, что `latest_no`."""
        return await self._session.scalar(
            select(func.max(Entry.no)).where(Entry.discussion_id == discussion_id)
        )

    async def latest_area_no(self, area_id: uuid.UUID) -> int | None:
        """Номер последней записи дела области — по тому же правилу, что `latest_no`."""
        return await self._session.scalar(
            select(func.max(Entry.no)).where(Entry.area_id == area_id)
        )

    async def get_by_no(self, task_id: uuid.UUID, no: int) -> Entry | None:
        """Одна запись по её номеру внутри задачи — адрес из ссылки `TRK-42#12`."""
        return await self._get(Entry.task_id == task_id, no)

    async def get_by_project_no(self, project_id: uuid.UUID, no: int) -> Entry | None:
        """Одна запись дела проекта по номеру — адрес из ссылки `TRK#7`."""
        return await self._get(Entry.project_id == project_id, no)

    async def get_by_area_no(self, area_id: uuid.UUID, no: int) -> Entry | None:
        """Одна запись дела области по номеру — адрес из ссылки `TRK/promotion#3`."""
        return await self._get(Entry.area_id == area_id, no)

    async def get_by_discussion_no(self, discussion_id: uuid.UUID, no: int) -> Entry | None:
        """Одна запись дела обсуждения по номеру — адрес из ссылки `TRK~7#3`."""
        return await self._get(Entry.discussion_id == discussion_id, no)

    async def _get(self, owned: ColumnElement[bool], no: int) -> Entry | None:
        statement = select(Entry).where(owned, Entry.no == no)
        return (await self._session.scalars(statement)).one_or_none()

    async def existing_nos(self, task_id: uuid.UUID, nos: Sequence[int]) -> set[int]:
        """Какие из перечисленных номеров в задаче есть. Одним запросом на весь список.

        Проверка ссылок записи идёт по этому методу: список `refs` короткий, но запрос
        на каждую ссылку превратил бы подшивку записи в десяток обращений к базе.
        """
        return await self._existing(Entry.task_id == task_id, nos)

    async def existing_project_nos(self, project_id: uuid.UUID, nos: Sequence[int]) -> set[int]:
        """Какие из перечисленных номеров есть в деле проекта — для ссылок `TRK#7`."""
        return await self._existing(Entry.project_id == project_id, nos)

    async def existing_area_nos(self, area_id: uuid.UUID, nos: Sequence[int]) -> set[int]:
        """Какие из перечисленных номеров есть в деле области — для `TRK/promotion#3`."""
        return await self._existing(Entry.area_id == area_id, nos)

    async def existing_discussion_nos(
        self, discussion_id: uuid.UUID, nos: Sequence[int]
    ) -> set[int]:
        """Какие из перечисленных номеров есть в деле обсуждения — для `TRK~7#3`."""
        return await self._existing(Entry.discussion_id == discussion_id, nos)

    async def _existing(self, owned: ColumnElement[bool], nos: Sequence[int]) -> set[int]:
        if not nos:
            return set()
        statement = select(Entry.no).where(owned, Entry.no.in_(set(nos)))
        return set(await self._session.scalars(statement))

    async def list_page(
        self,
        task_id: uuid.UUID,
        *,
        nos: Sequence[int] | None = None,
        types: Sequence[EntryType] | None = None,
        after_no: int | None = None,
        since: datetime | None = None,
        newest: bool = False,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[Entry]:
        """Страница записей задачи в порядке `no`, с телами и нагрузкой.

        `since` оставляет записи, поданные не раньше момента. `newest` ведёт страницы с
        конца дела (TRK-848): страница — последние `limit` записей, внутри неё по
        возрастанию `no`, а курсор ведёт к более старым; курсор такого обхода несёт два
        ключа, и прямой его не принимает.

        Порядок — номер в задаче, а не `(created_at, id)` общей пагинации: записи одной
        транзакции получают одно `created_at`, и только `no` даёт тот порядок, в котором
        их подшивали. Курсор — общий `encode_sort_cursor` из модуля пагинации: свой
        разбор курсора здесь запрещён правилом «одна реализация пагинации».

        `after_no` и `cursor` — не дубль: первый задаёт клиент («что случилось после
        последней сводки»), второй продолжает страницу и приезжает из `meta`. Действуют
        оба сразу, побеждает больший.
        """
        return await self._list_page(
            Entry.task_id == task_id,
            nos=nos,
            types=types,
            after_no=after_no,
            since=since,
            newest=newest,
            limit=limit,
            cursor=cursor,
        )

    async def list_project_page(
        self,
        project_id: uuid.UUID,
        *,
        nos: Sequence[int] | None = None,
        types: Sequence[EntryType] | None = None,
        attribute: str | None = None,
        text: str | None = None,
        exclude_nos: Collection[int] = (),
        after_no: int | None = None,
        limit: int | None = None,
        since: datetime | None = None,
        newest: bool = False,
        cursor: str | None = None,
    ) -> Page[Entry]:
        """Страница записей дела проекта в порядке `no` — то же, что `list_page` задачи.

        `attribute` сужает выдачу до истории одного атрибута (TRK#85): только
        `attribute_created`, `attribute_changed`, `attribute_removed` с этим именем в
        `payload.name`, без учёта регистра — то же сравнение, что у самих атрибутов
        (`attribute_lookup_name`). Складывается с `types` по «и», как и остальные фильтры.

        `exclude_nos` — номера, которых в выдаче быть не должно: так отбор `in_force`
        убирает заменённые записи. Какие заменены, выборка не считает — их называет
        сценарий (`app/services/decisions.py`), где у статуса одно место расчёта.
        """
        return await self._list_page(
            Entry.project_id == project_id,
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

    async def list_area_page(
        self,
        area_id: uuid.UUID,
        *,
        nos: Sequence[int] | None = None,
        types: Sequence[EntryType] | None = None,
        attribute: str | None = None,
        text: str | None = None,
        exclude_nos: Collection[int] = (),
        after_no: int | None = None,
        limit: int | None = None,
        since: datetime | None = None,
        newest: bool = False,
        cursor: str | None = None,
    ) -> Page[Entry]:
        """Страница записей дела области — те же фильтры, что у дела проекта, включая
        `exclude_nos` отбора `in_force` (решение TRK#57, раздел 5)."""
        return await self._list_page(
            Entry.area_id == area_id,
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

    async def list_discussion_page(
        self,
        discussion_id: uuid.UUID,
        *,
        nos: Sequence[int] | None = None,
        types: Sequence[EntryType] | None = None,
        attribute: str | None = None,
        text: str | None = None,
        after_no: int | None = None,
        limit: int | None = None,
        since: datetime | None = None,
        newest: bool = False,
        cursor: str | None = None,
    ) -> Page[Entry]:
        """Страница записей дела обсуждения — те же фильтры, что у дела области."""
        return await self._list_page(
            Entry.discussion_id == discussion_id,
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

    async def _list_page(
        self,
        owned: ColumnElement[bool],
        *,
        nos: Sequence[int] | None,
        types: Sequence[EntryType] | None,
        after_no: int | None,
        limit: int | None,
        cursor: str | None,
        attribute: str | None = None,
        text: str | None = None,
        exclude_nos: Collection[int] = (),
        since: datetime | None = None,
        newest: bool = False,
    ) -> Page[Entry]:
        size = resolve_limit(limit)
        statement = self._filtered(
            select(Entry).where(owned), nos=nos, types=types, attribute=attribute, text=text
        )
        if exclude_nos:
            statement = statement.where(Entry.no.not_in(list(exclude_nos)))
        if since is not None:
            statement = statement.where(Entry.created_at >= since)
        if newest:
            return await self._newest_page(statement, size, after_no=after_no, cursor=cursor)
        boundary = after_no
        if cursor is not None:
            (cursor_no,), _ = decode_sort_cursor(cursor, arity=1)
            boundary = max(boundary, cursor_no) if boundary is not None else cursor_no
        if boundary is not None:
            statement = statement.where(Entry.no > boundary)
        statement = statement.order_by(Entry.no).limit(size + 1)
        rows = list(await self._session.scalars(statement))
        if len(rows) <= size:
            return Page(items=rows, next_cursor=None)
        page = rows[:size]
        last = page[-1]
        return Page(items=page, next_cursor=encode_sort_cursor([last.no], last.id))

    async def _newest_page(
        self,
        statement: Select[Any],
        size: int,
        *,
        after_no: int | None,
        cursor: str | None,
    ) -> Page[Entry]:
        """Страница с конца: записи с наибольшими `no`, отданные по возрастанию.

        Курсор — `[no самой старой записи страницы, 0]`: следующая страница берёт записи
        с меньшим `no`. Второй ключ только отличает этот курсор от прямого.
        """
        if after_no is not None:
            statement = statement.where(Entry.no > after_no)
        if cursor is not None:
            (cursor_no, _), _ = decode_sort_cursor(cursor, arity=2)
            statement = statement.where(Entry.no < cursor_no)
        rows = list(
            await self._session.scalars(statement.order_by(Entry.no.desc()).limit(size + 1))
        )
        if len(rows) <= size:
            return Page(items=rows[::-1], next_cursor=None)
        page = rows[:size][::-1]
        return Page(items=page, next_cursor=encode_sort_cursor([page[0].no, 0], page[0].id))

    async def count_for_task(self, task_id: uuid.UUID) -> int:
        """Сколько записей в деле задачи, всех типов."""
        statement = select(func.count()).select_from(Entry).where(Entry.task_id == task_id)
        return int(await self._session.scalar(statement) or 0)

    async def count_for_project(self, project_id: uuid.UUID) -> int:
        """Сколько записей в деле проекта, всех типов."""
        return await self._count(Entry.project_id == project_id)

    async def count_for_area(self, area_id: uuid.UUID) -> int:
        """Сколько записей в деле области, всех типов."""
        return await self._count(Entry.area_id == area_id)

    async def count_for_discussion(self, discussion_id: uuid.UUID) -> int:
        """Сколько записей в деле обсуждения, всех типов."""
        return await self._count(Entry.discussion_id == discussion_id)

    async def _count(self, owned: ColumnElement[bool]) -> int:
        statement = select(func.count()).select_from(Entry).where(owned)
        return int(await self._session.scalar(statement) or 0)

    @staticmethod
    def _filtered(
        statement: Select[Any],
        *,
        nos: Sequence[int] | None,
        types: Sequence[EntryType] | None,
        attribute: str | None = None,
        text: str | None = None,
    ) -> Select[Any]:
        """Фильтры выборки записей. Пустой список — это «ничего», а не «всё».

        Разница существенная: `types=[]` после отбора клиентом нулевого набора типов
        обязан дать пустую страницу, а не всё дело. Поэтому проверяется `is None`.

        `attribute` (только у дела проекта, TRK#85) сам сужает тип до
        `ATTRIBUTE_ENTRY_TYPES` и сравнивает `payload.name` без учёта регистра —
        `types`, переданный вместе с ним, продолжает действовать своим условием, и
        несовместимая пара (скажем, `types=["note"]` с `attribute=...`) даёт пустую
        страницу, а не отказ: то же правило, что у пустого `nos`.

        `text` (дела проекта и области, решение TRK#48, раздел 3) — подстрока заголовка
        или тела без учёта регистра, общим `ilike_contains`. Своего индекса у неё нет: условие
        на владельца уже сузило выборку до одного дела по индексу `(project_id, no)` или
        `(area_id, no)`, и подстрока проверяется только на его записях (замер на 646
        заметках — `decision` в деле TRK-657).
        """
        return statement.where(
            *_filter_conditions(nos=nos, types=types, attribute=attribute, text=text)
        )

    async def headings(self, task_id: uuid.UUID) -> list[EntryHeading]:
        """Опись дела: заголовки всех записей задачи, без тел и без нагрузки целиком.

        Выбираются только нужные колонки: тела записей бывают длинными, а опись
        входит в каждый пакет преемника и обязана оставаться дешёвой. Факты записи
        вырезаются из нагрузки прямо в запросе — см. `_facts_json`.
        """
        return await self._headings(Entry.task_id == task_id)

    async def heading_page(
        self,
        task_id: uuid.UUID,
        *,
        types: Sequence[EntryType] | None = None,
        after_no: int | None = None,
        only_open: bool = False,
        limit: int,
        cursor: str | None = None,
    ) -> Page[EntryHeading]:
        """Страница описи дела задачи без тел, в порядке `no`, и число всех подобранных.

        `total` — число записей по отбору (`types`, `after_no`, `only_open`) на момент
        чтения, курсор его не сужает. `only_open` оставляет замечания без резолюции и
        вопросы без ответа — те же, что считают `open_remarks` и `open_questions`.
        Курсор — тот же `encode_sort_cursor`, что у страницы с телами.
        """
        conditions: list[ColumnElement[bool]] = [Entry.task_id == task_id]
        if types is not None:
            conditions.append(Entry.type.in_(list(types)))
        if after_no is not None:
            conditions.append(Entry.no > after_no)
        if only_open:
            conditions.append(
                or_(and_(_IS_QUESTION, _no_answer()), and_(_IS_REMARK, _no_resolution()))
            )
        total = int(
            await self._session.scalar(select(func.count()).select_from(Entry).where(*conditions))
            or 0
        )
        if cursor is not None:
            (cursor_no,), _ = decode_sort_cursor(cursor, arity=1)
            conditions.append(Entry.no > cursor_no)
        rows = await self._headings(and_(*conditions), limit=limit + 1)
        if len(rows) <= limit:
            return Page(items=rows, next_cursor=None, total=total)
        shown = rows[:limit]
        last = await self._session.scalar(
            select(Entry.id).where(Entry.task_id == task_id, Entry.no == shown[-1].no)
        )
        assert last is not None
        return Page(items=shown, next_cursor=encode_sort_cursor([shown[-1].no], last), total=total)

    async def owned_heading_page(
        self,
        owned: ColumnElement[bool],
        *,
        nos: Sequence[int] | None = None,
        types: Sequence[EntryType] | None = None,
        text: str | None = None,
        exclude_nos: Collection[int] = (),
        after_no: int | None = None,
        limit: int,
        cursor: str | None = None,
    ) -> Page[EntryHeading]:
        """Страница описи дела проекта или области без тел, в порядке `no`, и число всех
        подобранных: те же отборы, что у `list_project_page`, и та же форма, что у
        `heading_page` задачи.

        `owned` — условие владельца дела (`Entry.project_id == …` или `Entry.area_id == …`).
        `total` — число записей по отбору на момент
        чтения, курсор его не сужает.
        """
        conditions = [owned, *_filter_conditions(nos=nos, types=types, text=text)]
        if exclude_nos:
            conditions.append(Entry.no.not_in(list(exclude_nos)))
        if after_no is not None:
            conditions.append(Entry.no > after_no)
        total = int(
            await self._session.scalar(select(func.count()).select_from(Entry).where(*conditions))
            or 0
        )
        if cursor is not None:
            (cursor_no,), _ = decode_sort_cursor(cursor, arity=1)
            conditions.append(Entry.no > cursor_no)
        rows = await self._headings(and_(*conditions), limit=limit + 1)
        if len(rows) <= limit:
            return Page(items=rows, next_cursor=None, total=total)
        shown = rows[:limit]
        last = await self._session.scalar(select(Entry.id).where(owned, Entry.no == shown[-1].no))
        assert last is not None
        return Page(items=shown, next_cursor=encode_sort_cursor([shown[-1].no], last), total=total)

    async def project_headings(self, project_id: uuid.UUID) -> list[EntryHeading]:
        """Опись дела проекта для `get_project`: те же строки, что у задачи, но без решений и
        заметок (решение TRK#48, раздел 3).

        Записи знания приходят в чтении проекта своими списками — действующие ссылкой и
        заголовком (`project_replaceables`), — и в описи стояли бы второй раз. Их сотни: с
        646 заметками опись одна стоила ≈ 87 тыс. токенов (TRK-598#11).
        """
        return await self._headings(
            and_(Entry.project_id == project_id, Entry.type.not_in(REPLACEABLE_ENTRY_TYPES))
        )

    async def area_headings(self, area_id: uuid.UUID) -> list[EntryHeading]:
        """Опись дела области — та же форма, что у проекта: без решений и заметок, они
        приходят в чтении области своими списками (решение TRK#57, раздел 6)."""
        return await self._headings(
            and_(Entry.area_id == area_id, Entry.type.not_in(REPLACEABLE_ENTRY_TYPES))
        )

    async def project_decisions(self, project_ids: Sequence[uuid.UUID]) -> list[Entry]:
        """Решения проекта — записи `decision` дел этих проектов, по проекту и номеру.

        Все сразу, а не страницей: статус решения считается из `supersedes` всех более
        поздних решений проекта (`app/domain/decisions.py`), и без любого из них статус
        вышел бы неверным. Решений в проекте единицы и десятки — это выборы, которые
        переживают задачи, а не ход работы. Тела едут вместе с записью: чтение проекта
        их не отдаёт, но карточке решения в интерфейсе они нужны тем же запросом.
        """
        if not project_ids:
            return []
        return await self._decisions(Entry.project_id.in_(list(project_ids)), Entry.project_id)

    async def area_decisions(self, area_ids: Sequence[uuid.UUID]) -> list[Entry]:
        """Решения областей — записи `decision` дел этих областей, по области и номеру:
        то же, что `project_decisions`, для ссылок задач на решения области."""
        if not area_ids:
            return []
        return await self._decisions(Entry.area_id.in_(list(area_ids)), Entry.area_id)

    async def _decisions(self, owned: ColumnElement[bool], owner: Any) -> list[Entry]:
        statement = (
            select(Entry).where(owned, Entry.type == EntryType.DECISION).order_by(owner, Entry.no)
        )
        return list(await self._session.scalars(statement))

    async def project_decision_reviews(self, project_ids: Sequence[uuid.UUID]) -> list[Entry]:
        """Записи `decision_review` дел этих проектов — проверки решений человеком (TRK-755)."""
        if not project_ids:
            return []
        return await self._reviews(Entry.project_id.in_(list(project_ids)), Entry.project_id)

    async def area_decision_reviews(self, area_ids: Sequence[uuid.UUID]) -> list[Entry]:
        """То же, что `project_decision_reviews`, для дел областей."""
        if not area_ids:
            return []
        return await self._reviews(Entry.area_id.in_(list(area_ids)), Entry.area_id)

    async def _reviews(self, owned: ColumnElement[bool], owner: Any) -> list[Entry]:
        statement = (
            select(Entry)
            .where(owned, Entry.type == EntryType.DECISION_REVIEW)
            .order_by(owner, Entry.no)
        )
        return list(await self._session.scalars(statement))

    async def decision_facts(
        self, *, project_id: uuid.UUID | None, access: ProjectAccess = UNRESTRICTED
    ) -> list[DecisionFact]:
        """Решения и проверки решений дел проектов и их областей, без тел, по `seq`.

        Для списка решений и счётчика непроверенных (TRK-755). Названный проект читается
        любой, в том числе архивный; без названия — только неархивные проекты, открытые
        доступу вызова. Области — только неархивные: решения архивной области в списке
        не нужны. Статус считает вызывающий (`app/services/decisions.py`): ему нужны
        записи `decision` и `decision_review` дела целиком.
        """
        types = [EntryType.DECISION, EntryType.DECISION_REVIEW]
        columns = (
            Entry.id,
            Entry.seq,
            Entry.no,
            Entry.type,
            Entry.title,
            Entry.created_by_kind,
            Entry.created_by_signature,
            Entry.created_at,
            Entry.refs,
            Entry.payload,
        )
        scope = open_to(access, Project.id)
        if project_id is not None:
            scope = and_(scope, Project.id == project_id)
        else:
            scope = and_(scope, Project.archived_at.is_(None))
        in_project = (
            select(*columns, Project.key.label("project_key"), Entry.project_id.label("owner_id"))
            .join(Project, Project.id == Entry.project_id)
            .where(Entry.type.in_(types), scope)
        )
        in_area = (
            select(
                *columns,
                Project.key.label("project_key"),
                Area.key.label("area_key"),
                Entry.area_id.label("owner_id"),
            )
            .join(Area, Area.id == Entry.area_id)
            .join(Project, Project.id == Area.project_id)
            .where(Entry.type.in_(types), Area.archived_at.is_(None), scope)
        )
        facts: list[DecisionFact] = []
        for area_key, statement in ((False, in_project), (True, in_area)):
            for row in await self._session.execute(statement):
                facts.append(
                    DecisionFact(
                        id=row.id,
                        seq=row.seq,
                        no=row.no,
                        type=row.type,
                        title=row.title,
                        author=Author(kind=row.created_by_kind, signature=row.created_by_signature),
                        created_at=row.created_at,
                        refs=list(row.refs),
                        payload=row.payload,
                        owner_id=row.owner_id,
                        owner=(
                            format_area_address(row.project_key, row.area_key)
                            if area_key
                            else row.project_key
                        ),
                        area=format_area_address(row.project_key, row.area_key)
                        if area_key
                        else None,
                    )
                )
        return sorted(facts, key=lambda fact: fact.seq)

    async def project_review_facts(
        self, project_id: uuid.UUID
    ) -> list[tuple[int, EntryType, dict[str, Any]]]:
        """Факты проверки решений дела проекта: записи `decision_review` и номера решений,
        подписанных человеком, — номер, тип и нагрузка, без тел."""
        return await self._review_facts(Entry.project_id == project_id)

    async def area_review_facts(
        self, area_id: uuid.UUID
    ) -> list[tuple[int, EntryType, dict[str, Any]]]:
        """То же, что `project_review_facts`, для дела области."""
        return await self._review_facts(Entry.area_id == area_id)

    async def _review_facts(
        self, owned: ColumnElement[bool]
    ) -> list[tuple[int, EntryType, dict[str, Any]]]:
        statement = (
            select(Entry.no, Entry.type, Entry.payload)
            .where(
                owned,
                or_(
                    Entry.type == EntryType.DECISION_REVIEW,
                    and_(
                        Entry.type == EntryType.DECISION,
                        Entry.created_by_kind == AuthorKind.HUMAN,
                    ),
                ),
            )
            .order_by(Entry.no)
        )
        rows: list[Any] = list(await self._session.execute(statement))
        return [(row.no, row.type, row.payload) for row in rows]

    async def project_replaceables(
        self, project_id: uuid.UUID
    ) -> list[tuple[int, EntryType, str, dict[str, Any]]]:
        """Решения и заметки дела проекта — номер, тип, заголовок и нагрузка, без тел.

        Все сразу, как `project_decisions`: статус записи знания считается из
        `supersedes` всех более поздних записей её типа (`app/domain/decisions.py`).
        Тела не выбираются: этот запрос идёт перед каждой страницей чтения дела, где есть
        решение или заметка, и перед каждой заменой, а заметок в деле — сотни. Заголовок
        нужен чтению проекта: действующие решения и заметки стоят в нём ссылкой и
        заголовком вместо строк описи (`project_headings`).
        """
        return await self._replaceables(Entry.project_id == project_id)

    async def area_replaceables(
        self, area_id: uuid.UUID
    ) -> list[tuple[int, EntryType, str, dict[str, Any]]]:
        """Решения и заметки дела области — то же, что `project_replaceables`: статус у
        них считается тем же правилом (решение TRK#57, раздел 5)."""
        return await self._replaceables(Entry.area_id == area_id)

    async def _replaceables(
        self, owned: ColumnElement[bool]
    ) -> list[tuple[int, EntryType, str, dict[str, Any]]]:
        statement = (
            select(Entry.no, Entry.type, Entry.title, Entry.payload)
            .where(owned, Entry.type.in_(REPLACEABLE_ENTRY_TYPES))
            .order_by(Entry.no)
        )
        rows: list[Any] = list(await self._session.execute(statement))
        return [(row.no, row.type, row.title, row.payload) for row in rows]

    async def project_decision_seqs(self, project_id: uuid.UUID) -> list[tuple[int, int]]:
        """Пары «номер и `seq`» всех решений дела проекта, по номеру, без тел.

        Для блока `state` задачи (`project_decisions_after_card`): граница «после правки
        разделов» сравнивается по `seq`, а не по времени, как у обсуждений
        (`discussion_entries_after_card`): записи одной транзакции делят `created_at`.
        """
        statement = (
            select(Entry.no, Entry.seq)
            .where(Entry.project_id == project_id, Entry.type == EntryType.DECISION)
            .order_by(Entry.no)
        )
        return [(row.no, row.seq) for row in await self._session.execute(statement)]

    async def card_edit_seq(self, task_id: uuid.UUID) -> int:
        """`seq` последней записи `created` или `section_changed` дела задачи; 0 без неё."""
        statement = select(func.max(Entry.seq)).where(
            Entry.task_id == task_id,
            Entry.type.in_([EntryType.CREATED, EntryType.SECTION_CHANGED]),
        )
        return (await self._session.scalar(statement)) or 0

    async def _headings(
        self, owned: ColumnElement[bool], *, limit: int | None = None
    ) -> list[EntryHeading]:
        statement = (
            select(
                Entry.no,
                Entry.type,
                Entry.created_by_kind,
                Entry.created_by_signature,
                Entry.created_at,
                Entry.title,
                Entry.action_id,
                _facts_json().label("facts"),
            )
            .where(owned)
            .order_by(Entry.no)
        )
        if limit is not None:
            statement = statement.limit(limit)
        rows: list[Any] = list(await self._session.execute(statement))
        return [
            EntryHeading(
                no=row.no,
                type=row.type,
                author=Author(kind=row.created_by_kind, signature=row.created_by_signature),
                created_at=row.created_at,
                title=row.title,
                facts=_read_facts(row.type, row.facts),
                action_id=row.action_id,
            )
            for row in rows
        ]

    # --- Факты для проверок перехода -------------------------------------------------

    async def last_entry_into_status(self, task_id: uuid.UUID, status: TaskStatus) -> int | None:
        """Номер последней записи о переходе **в** этот статус.

        От неё считаются оба правила с нижней границей: и «сводка после последнего
        входа в `in_progress`», и «вердикты после последнего входа в `in_progress`».
        Задача, взятая повторно, старой справкой и старыми вердиктами не закрывается.
        """
        statement = select(func.max(Entry.no)).where(
            Entry.task_id == task_id,
            Entry.type == EntryType.STATUS_CHANGED,
            Entry.payload["to"].astext == status.value,
        )
        return await self._session.scalar(statement)

    async def first_entry_into_status(self, task_id: uuid.UUID, status: TaskStatus) -> int | None:
        """Номер первой записи о переходе **в** этот статус: от неё проверки задачи заморожены."""
        statement = select(func.min(Entry.no)).where(
            Entry.task_id == task_id,
            Entry.type == EntryType.STATUS_CHANGED,
            Entry.payload["to"].astext == status.value,
        )
        return await self._session.scalar(statement)

    async def has_entry_after(
        self,
        task_id: uuid.UUID,
        type: EntryType,
        *,
        after_no: int,
    ) -> bool:
        """Есть ли в задаче запись такого типа с номером больше указанного."""
        exists = (
            select(1)
            .where(Entry.task_id == task_id, Entry.type == type, Entry.no > after_no)
            .exists()
        )
        return bool(await self._session.scalar(select(exists)))

    async def last_verdict_outcomes(
        self,
        task_id: uuid.UUID,
        *,
        after_no: int,
    ) -> dict[int, VerdictOutcome]:
        """Исход последнего вердикта по каждой проверке — среди подшитых после `after_no`.

        Нижняя граница обязательна и не имеет значения по умолчанию: вердикт
        засчитывается только в том заходе, в котором подшит (TRK#117).
        Граница со значением по умолчанию однажды осталась бы непереданной, и метод
        молча вернул бы вердикты за всю жизнь задачи — ровно то поведение, от которого
        правило уходит.

        `DISTINCT ON` по номеру проверки с сортировкой по убыванию `no`: база сама
        оставляет по одной, самой свежей строке на проверку. Считать в Python значило бы
        вычитывать все вердикты задачи ради последних. Порядок — тот же `no`, что и у
        границы: внутри задачи он и есть порядок подшивки (номера выдаются под
        блокировкой строки задачи), и вторая мера времени здесь только сбивала бы.
        """
        check_no = Entry.payload["check_no"].as_integer()
        outcome = Entry.payload["outcome"].astext
        statement = (
            select(check_no.label("check_no"), outcome.label("outcome"))
            .where(
                Entry.task_id == task_id,
                Entry.type == EntryType.VERDICT,
                Entry.no > after_no,
            )
            .distinct(check_no)
            .order_by(check_no, Entry.no.desc())
        )
        rows: list[Any] = list(await self._session.execute(statement))
        return {row.check_no: VerdictOutcome(row.outcome) for row in rows}

    # --- Пакет преемника -------------------------------------------------------------

    async def last_summary(self, task_id: uuid.UUID) -> Entry | None:
        """Последняя сводка задачи. Последняя главнее предыдущих (TRK#130)."""
        return (await self._session.scalars(latest_summary(task_id, Entry))).first()

    async def last_status_change(self, task_id: uuid.UUID) -> Entry | None:
        """Последняя запись о переходе статуса: из её нагрузки блок `state` берёт причину."""
        statement = (
            select(Entry)
            .where(Entry.task_id == task_id, Entry.type == EntryType.STATUS_CHANGED)
            .order_by(Entry.no.desc())
            .limit(1)
        )
        return (await self._session.scalars(statement)).first()

    async def open_questions(self, task_id: uuid.UUID) -> list[Entry]:
        """Вопросы задачи без ответа, в порядке подшивки.

        Один запрос отдаёт и список для пакета преемника, и оба счётчика признаков:
        второй запрос ради `open_questions` считал бы то же самое ещё раз.
        """
        statement = _unanswered(
            select(Entry).where(Entry.task_id == task_id, _IS_QUESTION)
        ).order_by(Entry.no)
        return list(await self._session.scalars(statement))

    async def first_answer_no(self, task_id: uuid.UUID, question_no: int) -> int | None:
        """Номер первого ответа на вопрос задачи; `None` — вопрос ещё открыт.

        Тот же признак открытости, что у `_unanswered`: ответ — запись `answer` той же
        задачи с этим `question_no`, любого исхода. Отдельным запросом, а не через
        список открытых: снятию нужен один вопрос и номер закрывшей его записи —
        его называет отказ `already_answered`.
        """
        statement = select(func.min(Entry.no)).where(
            Entry.task_id == task_id,
            Entry.type == EntryType.ANSWER,
            Entry.payload["question_no"].as_integer() == question_no,
        )
        return await self._session.scalar(statement)

    async def open_remarks(self, task_id: uuid.UUID) -> list[Entry]:
        """Замечания задачи без резолюции, в порядке подшивки.

        Тот же приём, что у открытых вопросов: один запрос отдаёт и список для пакета
        преемника, и признак `open_remarks` — его значение это длина списка.
        """
        statement = _unresolved(select(Entry).where(Entry.task_id == task_id, _IS_REMARK)).order_by(
            Entry.no
        )
        return list(await self._session.scalars(statement))

    # --- Дело обсуждения ---------------------------------------------------------------

    async def discussion_open_questions(self, discussion_id: uuid.UUID) -> list[Entry]:
        """Вопросы обсуждения без ответа, в порядке подшивки: факт закрытия обсуждения."""
        statement = unanswered_in_discussion(
            select(Entry).where(Entry.discussion_id == discussion_id, _IS_QUESTION)
        ).order_by(Entry.no)
        return list(await self._session.scalars(statement))

    async def first_discussion_answer_no(
        self, discussion_id: uuid.UUID, question_no: int
    ) -> int | None:
        """Номер первого ответа на вопрос обсуждения; `None` — вопрос ещё открыт.

        Двойник `first_answer_no` дела задачи: тот же признак открытости, другой владелец.
        """
        statement = select(func.min(Entry.no)).where(
            Entry.discussion_id == discussion_id,
            Entry.type == EntryType.ANSWER,
            Entry.payload["question_no"].as_integer() == question_no,
        )
        return await self._session.scalar(statement)

    async def last_conclusion(self, discussion_id: uuid.UUID) -> Entry | None:
        """Последний итог обсуждения: он главнее предыдущих, как сводка у задачи."""
        statement = (
            select(Entry)
            .where(Entry.discussion_id == discussion_id, Entry.type == EntryType.CONCLUSION)
            .order_by(Entry.no.desc())
            .limit(1)
        )
        return (await self._session.scalars(statement)).first()

    async def last_conclusions(
        self, discussion_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, Entry]:
        """Последний итог каждого из названных обсуждений одним запросом — для пакета
        преемника, где обсуждений у задачи несколько (`last_conclusion` — одного)."""
        if not discussion_ids:
            return {}
        statement = (
            select(Entry)
            .where(
                Entry.discussion_id.in_(list(discussion_ids)),
                Entry.type == EntryType.CONCLUSION,
            )
            .distinct(Entry.discussion_id)
            .order_by(Entry.discussion_id, Entry.no.desc())
        )
        return {
            entry.discussion_id: entry
            for entry in await self._session.scalars(statement)
            if entry.discussion_id is not None
        }

    async def discussion_entries_after_card(self, task_id: uuid.UUID) -> list[str]:
        """Итоги и записи человека в обсуждениях задачи после последней правки её разделов
        — ссылками `TRK~7#5`, по адресу и номеру (решение `TRK#51`, п. 5).

        Граница — `seq` последней записи `created` или `section_changed` дела задачи, как
        у `decisions_after_card` (`app/domain/state.py`): работу задают и обсуждения, и
        итог, подшитый после постановки, она могла не учесть. Сравнение по `seq`, а не по
        времени: записи одной транзакции делят `created_at`. Берутся привязанные сейчас
        обсуждения, открытые и закрытые; записи человека — его записи агентских типов
        (вопрос, ответ, заметка), служебные — нет.
        """
        cut = (
            select(func.max(Entry.seq))
            .where(
                Entry.task_id == task_id,
                Entry.type.in_([EntryType.CREATED, EntryType.SECTION_CHANGED]),
            )
            .scalar_subquery()
        )
        statement = (
            select(Project.key, Discussion.number, Entry.no)
            .join(DiscussionTask, DiscussionTask.discussion_id == Entry.discussion_id)
            .join(Discussion, Discussion.id == Entry.discussion_id)
            .join(Project, Project.id == Discussion.project_id)
            .where(
                DiscussionTask.task_id == task_id,
                Entry.seq > func.coalesce(cut, 0),
                or_(
                    Entry.type == EntryType.CONCLUSION,
                    and_(
                        Entry.created_by_kind == AuthorKind.HUMAN,
                        Entry.type.in_(sorted(AGENT_ENTRY_TYPES)),
                    ),
                ),
            )
            .order_by(Project.key, Discussion.number, Entry.no)
        )
        return [
            format_discussion_entry_ref(format_discussion_address(key, number), no)
            for key, number, no in await self._session.execute(statement)
        ]

    async def open_discussion_questions_of_task(
        self, task_id: uuid.UUID
    ) -> list[tuple[Entry, str]]:
        """Вопросы без ответа в незакрытых обсуждениях, к которым привязана задача, — пары
        «вопрос и адрес обсуждения», по адресу и номеру.

        Отсюда карточка задачи считает свою долю признаков `open_questions` и
        `open_blocking_questions` (решение `TRK#51`, п. 4), а проверка входа в работу —
        адреса вопросов `TRK~7#3`. Двойник подзапроса поиска —
        `app/db/repositories/discussions.py`, `open_discussion_question_count`.
        """
        statement = unanswered_in_discussion(
            select(Entry, Project.key, Discussion.number)
            .join(DiscussionTask, DiscussionTask.discussion_id == Entry.discussion_id)
            .join(Discussion, Discussion.id == Entry.discussion_id)
            .join(Project, Project.id == Discussion.project_id)
            .where(
                DiscussionTask.task_id == task_id,
                Discussion.status == DiscussionStatus.OPEN,
                _IS_QUESTION,
            )
        ).order_by(Project.key, Discussion.number, Entry.no)
        return [
            (entry, format_discussion_address(project_key, number))
            for entry, project_key, number in await self._session.execute(statement)
        ]

    async def latest_warning(self, task_id: uuid.UUID) -> Entry | None:
        """Последнее предупреждение задачи, открытое или нет. У задачи оно одно — закрытие
        бывает один раз, — но «последнее» не полагается на это молча."""
        statement = (
            select(Entry)
            .where(Entry.task_id == task_id, _IS_WARNING)
            .order_by(Entry.no.desc())
            .limit(1)
        )
        return (await self._session.scalars(statement)).first()

    async def first_warning_reaction(self, task_id: uuid.UUID, *, after_no: int) -> int | None:
        """Номер первой реакции на предупреждение — `acceptance` или `remark` после него.

        `None` — реакции нет, предупреждение открыто. Тот же набор типов
        (`WARNING_REACTIONS`), что у признака карточки и у подзапроса поиска.
        """
        statement = select(func.min(Entry.no)).where(
            Entry.task_id == task_id,
            Entry.type.in_(WARNING_REACTIONS),
            Entry.no > after_no,
        )
        return await self._session.scalar(statement)

    async def count_open_warnings(self, access: ProjectAccess = UNRESTRICTED) -> int:
        """Сколько задач несут открытое предупреждение — число для первого экрана.

        Задачи архивных проектов не считаются, как вопросы во «входящей» (TRK#101):
        реагировать на них нельзя, пока проект не восстановлен. Считаются записи
        `warning`, а не задачи, — у задачи предупреждение одно.
        """
        statement = _without_reaction(
            select(func.count())
            .select_from(Entry)
            .join(Task, Task.id == Entry.task_id)
            .where(
                _IS_WARNING, in_active_project(Task.project_id), open_to(access, Task.project_id)
            )
        )
        return await self._session.scalar(statement) or 0

    # --- Черновики знания -----------------------------------------------------------

    async def count_open_drafts(self, task_id: uuid.UUID) -> int:
        """Признак `open_drafts` одной задачи — тем же запросом, что колонка и отбор поиска."""
        return await self._session.scalar(open_draft_count(task_id)) or 0

    async def draft_lifts(
        self, task_id: uuid.UUID, nos: Collection[int]
    ) -> list[tuple[int, str, int | None]]:
        """Подъёмы названных черновиков задачи: тройки «номер черновика, адрес подъёма,
        номер поднявшей записи в деле адресата», по возрастанию обоих номеров.

        Черновик без подъёма приезжает одной тройкой с `None` на третьем месте — внешнее
        соединение, а не второй запрос: чтение дела отличает «не поднят» от «не черновик».
        Номера, которые черновиками не являются, в выдачу не попадают. Подъёмы — те же
        `_lifting_entries`, что у признака `open_drafts`: число в карточке и пустые
        списки в чтении записей не разойдутся.
        """
        if not nos:
            return []
        draft, drafted = aliased(Entry), aliased(Task)
        lifts = union_all(*_lifting_entries(draft, drafted)).subquery().lateral()
        statement = (
            select(draft.no, draft_address_of(draft), lifts.c.no)
            .select_from(draft)
            .join(drafted, drafted.id == draft.task_id)
            .outerjoin(lifts, true())
            .where(draft.task_id == task_id, draft.no.in_(sorted(nos)), _is_draft(draft))
            .order_by(draft.no, lifts.c.no)
        )
        rows = await self._session.execute(statement)
        return [(no, address, lifted) for no, address, lifted in rows]

    # --- Вопросы поперёк задач -------------------------------------------------------

    async def questions_page(
        self,
        *,
        addressee: str | None = None,
        project_id: uuid.UUID | None = None,
        access: ProjectAccess = UNRESTRICTED,
        blocking: bool | None = None,
        open_only: bool = True,
        order: QuestionOrder = QuestionOrder.OLDEST,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[tuple[Entry, str]]:
        """Вопросы всех задач с фильтрами — «входящая» участника и её история.

        Порядок — сквозной `seq`: по возрастанию во «входящей» (дольше всех ждёт ответа
        самый старый вопрос, и он обязан быть первым), по убыванию в истории. `seq`
        монотонен и уникален, поэтому страницы не теряют и не задваивают записи при
        подшивке новых: в порядке «от свежих» новый вопрос встаёт перед первой
        страницей, а не посреди уже прочитанных.

        Курсор несёт порядок, в котором выдан: с курсором другого порядка страница
        пришла бы не та, о которой думает клиент, поэтому это `invalid_cursor`.

        Отдаёт пары «запись, ключ задачи»: у записи связи с задачей нет, только
        `task_id`, а читающему вопрос нужен адрес, по которому идти за делом.

        Задачи архивных проектов не попадают сюда, пока проект не назван
        `project_id` (`_in_project_or_active`).
        """
        size = resolve_limit(limit)
        statement = select(Entry, Task.key).join(Task, Task.id == Entry.task_id).where(_IS_QUESTION)
        if addressee is not None:
            statement = statement.where(addressed_to(addressee))
        statement = statement.where(
            _in_project_or_active(project_id), open_to(access, Task.project_id)
        )
        if blocking is not None:
            statement = statement.where(blocking_is(blocking))
        if open_only:
            statement = _unanswered(statement)
        newest = order is QuestionOrder.NEWEST
        if cursor is not None:
            (after_seq, cursor_order), _ = decode_sort_cursor(cursor, arity=2)
            if cursor_order != order.value:
                raise InvalidCursorError(
                    details={"cursor": cursor, "reason": "sort_mismatch", "expected": order.value}
                )
            statement = statement.where(Entry.seq < after_seq if newest else Entry.seq > after_seq)
        statement = statement.order_by(Entry.seq.desc() if newest else Entry.seq).limit(size + 1)
        rows = [(entry, key) for entry, key in await self._session.execute(statement)]
        if len(rows) <= size:
            return Page(items=rows, next_cursor=None)
        page = rows[:size]
        last_entry = page[-1][0]
        return Page(
            items=page,
            next_cursor=encode_sort_cursor([last_entry.seq, order.value], last_entry.id),
        )

    async def answers_to(
        self, questions: Sequence[Entry]
    ) -> dict[tuple[uuid.UUID, int], list[Entry]]:
        """Ответы на перечисленные вопросы — одним запросом на всю страницу.

        Ключ — пара «задача, номер вопроса»: ответ ссылается на вопрос номером
        `question_no` внутри той же задачи, а номера в разных задачах совпадают. Отбор
        в SQL идёт по двум наборам независимо (задачи и номера), и лишние пары, которые
        такой отбор пропускает, отбрасываются здесь: условие на пары кортежами по JSONB
        индекс не взял бы, а страница вопросов короткая.

        Ответы каждого вопроса — по номеру записи: первый ответ закрыл вопрос, остальные
        его дополняют (TRK#133). Вопрос без ответа в словаре не появляется.
        """
        wanted = {(question.task_id, question.no) for question in questions}
        if not wanted:
            return {}
        question_no = Entry.payload["question_no"].as_integer()
        statement = (
            select(Entry)
            .where(
                Entry.type == EntryType.ANSWER,
                Entry.task_id.in_({task_id for task_id, _ in wanted}),
                question_no.in_({no for _, no in wanted}),
            )
            .order_by(Entry.task_id, Entry.no)
        )
        answers: dict[tuple[uuid.UUID, int], list[Entry]] = {}
        for answer in await self._session.scalars(statement):
            pair = (answer.task_id, int(answer.payload["question_no"]))
            if pair in wanted:
                answers.setdefault(pair, []).append(answer)
        return answers

    async def remarks_page(
        self,
        *,
        author: str | None = None,
        project_id: uuid.UUID | None = None,
        access: ProjectAccess = UNRESTRICTED,
        open_only: bool = True,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[tuple[Entry, str]]:
        """Замечания всех задач с фильтрами — «входящая» замечаний.

        Устроена как `questions_page` и намеренно: та же сортировка по сквозному `seq`,
        тот же курсор, те же пары «запись, ключ задачи». Разница ровно одна — отбор идёт
        по автору записи, а не по адресату в нагрузке: у замечания адресата нет
        (TRK#135).
        """
        size = resolve_limit(limit)
        statement = select(Entry, Task.key).join(Task, Task.id == Entry.task_id).where(_IS_REMARK)
        if author is not None:
            statement = statement.where(authored_by(author))
        statement = statement.where(
            _in_project_or_active(project_id), open_to(access, Task.project_id)
        )
        if open_only:
            statement = _unresolved(statement)
        if cursor is not None:
            (after_seq,), _ = decode_sort_cursor(cursor, arity=1)
            statement = statement.where(Entry.seq > after_seq)
        statement = statement.order_by(Entry.seq).limit(size + 1)
        rows = [(entry, key) for entry, key in await self._session.execute(statement)]
        if len(rows) <= size:
            return Page(items=rows, next_cursor=None)
        page = rows[:size]
        last_entry = page[-1][0]
        return Page(items=page, next_cursor=encode_sort_cursor([last_entry.seq], last_entry.id))

    async def count_questions(
        self,
        *,
        addressee: str,
        access: ProjectAccess = UNRESTRICTED,
        blocking: bool | None = None,
        open_only: bool = True,
    ) -> int:
        """Сколько вопросов адресовано участнику — число без самих записей.

        Отдельно от `questions_page`, а не «посчитать длину страницы»: страница
        ограничена размером, и первый экран показывал бы не число вопросов, а размер
        страницы. Условия те же самые и берутся из тех же функций — иначе «входящая» и
        счётчик на первом экране однажды разошлись бы на одних и тех же данных.

        Вопросы в задачах архивных проектов не считаются — как во «входящей» без
        названного проекта (TRK#101).
        """
        statement = (
            select(func.count())
            .select_from(Entry)
            .join(Task, Task.id == Entry.task_id)
            .where(
                _IS_QUESTION,
                addressed_to(addressee),
                in_active_project(Task.project_id),
                open_to(access, Task.project_id),
            )
        )
        if blocking is not None:
            statement = statement.where(blocking_is(blocking))
        if open_only:
            statement = _unanswered(statement)
        return await self._session.scalar(statement) or 0

    # --- Лента журнала ---------------------------------------------------------------

    async def journal_page(
        self,
        *,
        after: int,
        task_ids: Sequence[uuid.UUID] | None = None,
        project_id: uuid.UUID | None = None,
        types: Sequence[EntryType] | None = None,
        access: ProjectAccess = UNRESTRICTED,
        limit: int | None = None,
    ) -> Page[tuple[Entry, str | None, str | None, str | None, str | None]]:
        """Хвост журнала: записи со сквозным номером больше `after`, по возрастанию.

        Отдельной таблицы событий нет — лента это та же таблица записей
        (TRK#148), поэтому и метод живёт здесь, а не в своём репозитории.

        Отдаёт пятёрки «запись, ключ задачи, ключ проекта, адрес области, адрес
        обсуждения»: у записи связи с владельцем нет, только `task_id`, `project_id`,
        `area_id` или `discussion_id`, а кадром ленты нечего адресовать без ключа. Непуст
        ровно один — ключ владельца: у записи задачи это ключ задачи, у записи дела
        проекта — ключ проекта, у записи дела области — её адрес `TRK/promotion`, у записи
        обсуждения — его адрес `TRK~7`. Соединения все внешние: у записи один владелец,
        остальных нет. Ключ проекта области и обсуждения — через свои псевдонимы таблицы
        проектов: прямой проект записи (`Entry.project_id`) у таких записей пуст.

        Отбор по проекту берёт дело проекта, дела его задач, областей и обсуждений: «всё
        о проекте» — одна лента.

        `task_ids` сужает хвост набором задач, а не одной: сессия ведёт несколько дел и
        ждёт новостей по ним одним вызовом. В хвост входят и записи обсуждений, к которым
        привязана хоть одна из задач (решение `TRK#51`, п. 4): агент, ждущий ответа по
        своей задаче, ждёт его в обсуждении. `None` — «все задачи»; пустой набор сюда не
        приезжает (`app/domain/journal.py`, `resolve_task_keys`).

        Ложится на уникальный индекс по `seq`: чтение всегда идёт с конца, а фильтры
        сужают уже прочитанный хвост.
        """
        size = resolve_limit(limit)
        area_project = aliased(Project)
        discussion_project = aliased(Project)
        statement = (
            select(
                Entry,
                Task.key,
                Project.key,
                area_project.key,
                Area.key,
                discussion_project.key,
                Discussion.number,
            )
            .outerjoin(Task, Task.id == Entry.task_id)
            .outerjoin(Project, Project.id == Entry.project_id)
            .outerjoin(Area, Area.id == Entry.area_id)
            .outerjoin(area_project, area_project.id == Area.project_id)
            .outerjoin(Discussion, Discussion.id == Entry.discussion_id)
            .outerjoin(discussion_project, discussion_project.id == Discussion.project_id)
        )
        statement = self._journal_scoped(
            statement,
            after=after,
            task_ids=task_ids,
            project_id=project_id,
            types=types,
            access=access,
        )
        statement = statement.order_by(Entry.seq).limit(size + 1)
        rows = [
            (
                entry,
                task_key,
                project_key,
                None if area_key is None else format_area_address(area_project_key, area_key),
                None
                if discussion_number is None
                else format_discussion_address(discussion_project_key, discussion_number),
            )
            for (
                entry,
                task_key,
                project_key,
                area_project_key,
                area_key,
                discussion_project_key,
                discussion_number,
            ) in await self._session.execute(statement)
        ]
        if len(rows) <= size:
            return Page(items=rows, next_cursor=None)
        page = rows[:size]
        last_entry = page[-1][0]
        return Page(items=page, next_cursor=encode_sort_cursor([last_entry.seq], last_entry.id))

    @staticmethod
    def _journal_scoped(
        statement: Select[Any],
        *,
        after: int,
        task_ids: Sequence[uuid.UUID] | None,
        project_id: uuid.UUID | None,
        types: Sequence[EntryType] | None,
        access: ProjectAccess,
    ) -> Select[Any]:
        """Условия отбора журнала: общие для страницы хвоста и для головы.

        Ждёт, что в `statement` внешними соединениями уже присоединены `Task`, `Area` и
        `Discussion` записи.
        """
        statement = statement.where(
            Entry.seq > after,
            # Проект записи — проект её владельца: задачи, дела проекта, области или
            # обсуждения. Закрытый доступу агента проект в ленте не виден (TRK~28#6).
            open_to(
                access,
                func.coalesce(
                    Task.project_id,
                    Entry.project_id,
                    Area.project_id,
                    Discussion.project_id,
                ),
            ),
        )
        if task_ids is not None:
            statement = statement.where(
                or_(
                    Entry.task_id.in_(list(task_ids)),
                    Entry.discussion_id.in_(discussion_ids_of_tasks(task_ids)),
                )
            )
        if project_id is not None:
            statement = statement.where(
                or_(
                    Task.project_id == project_id,
                    Entry.project_id == project_id,
                    Area.project_id == project_id,
                    Discussion.project_id == project_id,
                )
            )
        if types is not None:
            # Пустой список — это «ничего», а не «всё»: клиент, отобравший нулевой набор
            # типов, обязан получить пустую ленту, а не всю. Поэтому `is None`.
            statement = statement.where(Entry.type.in_(list(types)))
        return statement

    async def journal_head(
        self,
        *,
        task_ids: Sequence[uuid.UUID] | None = None,
        project_id: uuid.UUID | None = None,
        types: Sequence[EntryType] | None = None,
        access: ProjectAccess = UNRESTRICTED,
    ) -> int:
        """Голова журнала: наибольший `seq` записей по тому же отбору, что у `journal_page`.

        Видны только записи, доступные вызывающему. Нет подходящих записей — `0`: с
        этим номером хвост читается с начала, как и без отбора.
        """
        statement = (
            select(func.max(Entry.seq))
            .select_from(Entry)
            .outerjoin(Task, Task.id == Entry.task_id)
            .outerjoin(Area, Area.id == Entry.area_id)
            .outerjoin(Discussion, Discussion.id == Entry.discussion_id)
        )
        statement = self._journal_scoped(
            statement,
            after=0,
            task_ids=task_ids,
            project_id=project_id,
            types=types,
            access=access,
        )
        head = await self._session.scalar(statement)
        return head or 0

    async def latest_seq(self) -> int:
        """Номер последней подшитой записи; `0` на пустой установке.

        С него начинает поток, открытый без `Last-Event-ID`: клиент просит «что будет
        дальше», а не историю установки. Ноль как «журнал пуст» безопасен — `seq`
        выдаётся с единицы.
        """
        return int(await self._session.scalar(select(func.coalesce(func.max(Entry.seq), 0))) or 0)


#: Признак записи-вопроса. Отдельной константой, потому что участвует и в выборке
#: открытых вопросов задачи, и во «входящей» участника: две копии условия разъехались бы.
_IS_QUESTION = Entry.type == EntryType.QUESTION
_IS_REMARK = Entry.type == EntryType.REMARK
_IS_RESOLUTION = Entry.type == EntryType.RESOLUTION
_IS_WARNING = Entry.type == EntryType.WARNING


def addressed_to(value: str) -> ColumnElement[bool]:
    """Вопрос адресован названному участнику.

    Проверка вхождения в массив JSONB: `payload -> 'addressees' @> '["name"]'`. Ложится
    на частичный GIN-индекс по нагрузке вопросов, поэтому и «входящая», и счётчик
    первого экрана читают один индекс, а не два разных условия.
    """
    return Entry.payload["addressees"].contains([value])


def authored_by(signature: str) -> ColumnElement[bool]:
    """Запись подписана этой строкой — «мои замечания» в SQL.

    Сравнивается только подпись, без рода: имя участника и метка временного агента живут
    в одном пространстве имён и обе канонизируются в нижний регистр
    (`app/domain/authors.py`). Отбор по паре «род и подпись» пришлось бы объяснять
    клиенту, ничего не уточнив: двух авторов с одной подписью и разным родом в установке
    не бывает.
    """
    return Entry.created_by_signature == signature


def blocking_is(value: bool) -> ColumnElement[bool]:
    """Помечен ли вопрос как блокирующий — то же определение, что и в карточке.

    Питоновский двойник этого условия — `app/domain/case.py`, `is_blocking_question`:
    карточка считает признак из уже прочитанных записей, поиск — запросом. Разойдясь,
    они начнут отвечать по-разному на один вопрос, поэтому обе формы названы явно и
    сверяются тестом на одних и тех же данных.

    У записи не-вопроса ключа `blocking` в нагрузке нет, и `as_boolean()` даёт NULL:
    сравнение с ним ложно, то есть такая запись не попадёт ни в блокирующие, ни в
    неблокирующие. Условие поэтому всегда идёт вместе с `_IS_QUESTION`.
    """
    return Entry.payload["blocking"].as_boolean() == value


def open_remark_count(task_id: Any) -> Select[tuple[int]]:
    """Запрос «сколько у задачи замечаний без резолюции», годный и как подзапрос.

    Одно определение открытого замечания на весь проект: тот же `_unresolved`, что и у
    `open_remarks`, из которого карточка считает свой признак (`app/services/case.py`,
    `features`). `task_id` принимает и готовый идентификатор, и колонку внешнего запроса
    (`Task.id`) — тогда подзапрос считается для каждой строки выдачи списка.
    """
    return _unresolved(
        select(func.count()).select_from(Entry).where(Entry.task_id == task_id, _IS_REMARK)
    )


def open_warning_count(task_id: Any) -> Select[tuple[int]]:
    """Запрос «сколько у задачи открытых предупреждений» (0 или 1), годный и как подзапрос.

    Признак `open_warnings` в строке поиска и поле отбора того же имени. Питоновский
    двойник — `app/domain/case.py`, `open_warning`: карточка считает признак из описи.
    `task_id` принимает и идентификатор, и колонку внешнего запроса, как у
    `open_remark_count`.
    """
    return _without_reaction(
        select(func.count()).select_from(Entry).where(Entry.task_id == task_id, _IS_WARNING)
    )


def draft_address_of(entry: Any) -> ColumnElement[str]:
    """Адрес подъёма из нагрузки записи — SQL-двойник `app/domain/case.py`,
    `draft_address`: тот же ключ `draft_for`, `NULL` у записи без него."""
    return entry.payload[DRAFT_FIELD].astext


def _is_draft(entry: Any) -> ColumnElement[bool]:
    """Запись — черновик: решение или находка с адресом подъёма (`DRAFT_ENTRY_TYPES`)."""
    return and_(entry.type.in_(DRAFT_ENTRY_TYPES), draft_address_of(entry).is_not(None))


def _lifting_entries(draft: Any, drafted: Any) -> tuple[Select[tuple[int]], Select[tuple[int]]]:
    """Номера записей, которые поднимают черновик `draft` задачи `drafted` (решение TRK#57,
    раздел 8): в деле проекта и в деле области — два запроса, один из них всегда пуст.

    Подъём — это два условия, оба правило признака, а не догадка:

    - запись лежит в деле адресата: адрес подъёма — ключ проекта (`TRK`) или адрес
      области (`TRK/mcp`), и он сравнивается с ключом проекта или адресом области целиком,
      поэтому `TRK/mcp` проекта `TRK` не находит. Адресат ищется по адресу, а не по проекту
      задачи: задача могла переехать, а черновик остаётся черновиком для того дела,
      которое назвал;
    - запись называет черновик в `refs` текущим ключом задачи **или прежним**: ссылка на
      запись хранится как написана (TRK#127), и подъём, подшитый до переноса
      задачи, должен остаться подъёмом после него.

    Тип и автор записи не важны: поднимает любая запись адресата со ссылкой. Владелец
    находится соединением по адресу, а записи — по его индексу (`uq` на владельца и
    номер): сравнение с подзапросом в условии индексом не пользовалось бы, и отбор
    `open_drafts:` перебирал бы всю таблицу записей на каждый черновик. Проекты и области
    — свои псевдонимы: отбор задач соединяет проект во внешнем запросе. Черновик и его
    задача связаны с внешним запросом явно (`correlate`): сама собой связь находит только
    ближний уровень, а у признака черновик стоит двумя уровнями выше.
    """
    address = draft_address_of(draft)
    keys = func.jsonb_array_elements_text(
        drafted.previous_keys.op("||")(func.jsonb_build_array(drafted.key))
    ).table_valued("value")
    draft_refs = (
        select(func.array_agg(func.concat(keys.c.value, ENTRY_REF_SEPARATOR, draft.no)))
        .select_from(keys)
        .correlate(draft, drafted)
        .scalar_subquery()
    )

    project, in_project = aliased(Project), aliased(Entry)
    project_case = (
        select(in_project.no)
        .select_from(project)
        .join(in_project, in_project.project_id == project.id)
        .where(project.key == address, in_project.refs.op("?|", is_comparison=True)(draft_refs))
        .correlate(draft, drafted)
    )
    area, area_project, in_area = aliased(Area), aliased(Project), aliased(Entry)
    area_case = (
        select(in_area.no)
        .select_from(area)
        .join(area_project, area_project.id == area.project_id)
        .join(in_area, in_area.area_id == area.id)
        .where(
            func.concat(area_project.key, ADDRESS_SEPARATOR, area.key) == address,
            in_area.refs.op("?|", is_comparison=True)(draft_refs),
        )
        .correlate(draft, drafted)
    )
    return project_case, area_case


def open_draft_count(task_id: Any) -> Select[tuple[int]]:
    """Запрос «сколько у задачи неподнятых черновиков» — признак `open_drafts`.

    Черновик — решение или находка с адресом подъёма (`_is_draft`); неподнятый — ни одна
    запись дела адресата не называет его в `refs` (`_lifting_entries`). Одно определение
    на карточку (`count_open_drafts`), строку и отбор поиска и на `lifted_by` в чтении дела
    (`draft_lifts`): питоновского двойника нет, потому что карточке всё равно нужен
    запрос — дело адресата пакет задачи не читает. `task_id` принимает и идентификатор, и
    колонку внешнего запроса (`Task.id`), как у `open_remark_count`. Черновики ищутся
    среди решений и находок задачи (`ix_entries_task_id_type`), и подъём проверяется
    только у них.
    """
    draft, drafted = aliased(Entry), aliased(Task)
    lifted = or_(*(lifting.exists() for lifting in _lifting_entries(draft, drafted)))
    return (
        select(func.count())
        .select_from(draft)
        .join(drafted, drafted.id == draft.task_id)
        .where(draft.task_id == task_id, _is_draft(draft), ~lifted)
    )


def remarks_in_work_count(task_id: Any) -> Select[tuple[int]]:
    """Сколько замечаний принято в работу, а названная задача ещё не закрыта.

    Поле отбора `remarks_in_work` (TRK#169) и единственное условие поиска,
    которое смотрит на **чужую** задачу: ключ продолжения лежит в нагрузке резолюции, и
    соединение идёт по нему. Признаком карточки этот счёт намеренно не стал — он
    меняется, когда закрывается другая задача, без единой записи в этом деле.

    Считаются замечания, а не резолюции: `distinct` по `remark_no` — иначе второй разбор
    того же замечания удвоил бы счёт, ничего не изменив по сути.
    """
    continuation = aliased(Task)
    named = Entry.payload["task"].astext
    return (
        select(func.count(distinct(Entry.payload["remark_no"].as_integer())))
        .select_from(Entry)
        # Ключ продолжения хранится как написан, и задача с тех пор могла переехать в
        # другой проект: названная прежним ключом, она находится так же, как текущим
        # (TRK#112; `app/db/repositories/tasks.py`, `named_by`).
        .join(
            continuation,
            or_(
                continuation.key == named,
                continuation.previous_keys.op("@>")(func.jsonb_build_array(named)),
            ),
        )
        .where(
            Entry.task_id == task_id,
            _IS_RESOLUTION,
            Entry.payload["outcome"].astext == OUTCOME_WITH_CONTINUATION.value,
            continuation.status.not_in(CLOSED_STATUSES),
        )
    )


def continuation_of() -> ColumnElement[Any]:
    """Ключ задачи-продолжения из нагрузки резолюции — то же поле, что читает домен.

    Питоновский двойник — `app/domain/case.py`, `continuation_key`: карточка и опись
    берут ключ у прочитанной записи, отбор ищет его соединением.
    """
    return Entry.payload["task"].astext


def latest_summary(task_id: Any, *entities: Any) -> Select[Any]:
    """Последняя сводка задачи одной строкой — одно определение на карточку и на список.

    Последняя главнее предыдущих (TRK#130), и «последняя» здесь означает
    старшую по номеру внутри задачи, а не по времени: номера выдаются под блокировкой
    строки задачи и внутри дела и есть порядок подшивки. `max(created_at)` был бы вторым
    определением того же признака и разошёлся бы с карточкой на записях одной секунды.

    `task_id` объявлен как `Any` по той же причине, что у `open_blockers_of`: принимается
    и готовый идентификатор (карточка читает саму запись), и колонка внешнего запроса
    (`Task.id`) — тогда это подзапрос по каждой строке выдачи списка.
    """
    return (
        select(*entities)
        .where(Entry.task_id == task_id, Entry.type == EntryType.SUMMARY)
        .order_by(Entry.no.desc())
        .limit(1)
    )


def last_summary_at(task_id: Any) -> Select[tuple[datetime]]:
    """Время последней сводки — признак `last_summary_at` (TRK#158) в SQL.

    Питоновский двойник — `app/services/case.py`, `features`: карточка берёт время у уже
    прочитанной записи, список считает его подзапросом. Обе формы построены на одном
    запросе `latest_summary`, и это единственное, что удерживает их от расхождения.
    """
    return latest_summary(task_id, Entry.created_at)


def last_entry_at(task_id: Any) -> Select[tuple[datetime]]:
    """Время последней записи агента или человека — признак `last_entry_at` в SQL.

    Служебные типы не учитываются намеренно (TRK#158): `link_added`
    подшивается в оба дела, когда связь ставят с другой стороны, и задача, которой
    месяц никто не касался, выглядела бы живой от чужого действия.

    Порядок по `no`, а не по `created_at`: номер в задаче монотонен, у него есть
    уникальный индекс `(task_id, no)`, и обход с конца останавливается на первой
    учтённой записи — а последняя запись в деле чаще всего именно учтённая.

    `task_id` принимает и готовый идентификатор, и колонку внешнего запроса
    (`Task.id`) — тогда это подзапрос по каждой строке выдачи списка.
    """
    return (
        select(Entry.created_at)
        .where(Entry.task_id == task_id, Entry.type.in_(AGENT_ENTRY_TYPES))
        .order_by(Entry.no.desc())
        .limit(1)
    )


def open_question_count(task_id: Any, *, blocking: bool | None = None) -> Select[tuple[int]]:
    """Запрос «сколько у задачи вопросов без ответа», годный и как подзапрос.

    Одно определение открытого вопроса на весь проект: те же `_IS_QUESTION` и
    `_unanswered`, что и у `open_questions`, из которого карточка считает свои счётчики
    (`app/services/case.py`, `features`). Поиску нужны те же значения массово, поэтому
    здесь именно запрос, а не список: `task_id` принимает и готовый идентификатор, и
    колонку внешнего запроса (`Task.id`) — тогда подзапрос считается для каждой строки
    выдачи.

    Возвращается `Select`, а не результат: скоррелировать и превратить в скалярный
    подзапрос обязан вызывающий, потому что только он знает, во что этот счёт
    сравнивается.
    """
    statement = (
        select(func.count()).select_from(Entry).where(Entry.task_id == task_id, _IS_QUESTION)
    )
    if blocking is not None:
        statement = statement.where(blocking_is(blocking))
    return _unanswered(statement)


def _unresolved(statement: Select[Any]) -> Select[Any]:
    """Оставляет замечания, по которым в той же задаче нет ни одной `resolution`.

    Дословно то же правило, что и у вопроса с ответом: первый разбор закрывает замечание
    любым исходом, остальные дополняют (TRK#133). Оттого и форма та же —
    `NOT EXISTS`, а не подсчёт.
    """
    return statement.where(_no_resolution())


def _no_resolution() -> ColumnElement[bool]:
    resolution = aliased(Entry)
    return ~(
        select(1)
        .where(
            resolution.task_id == Entry.task_id,
            resolution.type == EntryType.RESOLUTION,
            resolution.payload["remark_no"].as_integer() == Entry.no,
        )
        .exists()
    )


def _no_answer() -> ColumnElement[bool]:
    answer = aliased(Entry)
    return ~(
        select(1)
        .where(
            answer.task_id == Entry.task_id,
            answer.type == EntryType.ANSWER,
            answer.payload["question_no"].as_integer() == Entry.no,
        )
        .exists()
    )


def _without_reaction(statement: Select[Any]) -> Select[Any]:
    """Оставляет предупреждения, после которых в той же задаче нет реакции.

    Реакция — `acceptance` или `remark` (`WARNING_REACTIONS`) с номером больше номера
    предупреждения. Ссылки на предупреждение у реакции нет: у задачи оно одно, и «после
    него» называет его однозначно. Форма — `NOT EXISTS`, как у вопросов и замечаний.
    """
    reaction = aliased(Entry)
    return statement.where(
        ~select(1)
        .where(
            reaction.task_id == Entry.task_id,
            reaction.type.in_(WARNING_REACTIONS),
            reaction.no > Entry.no,
        )
        .exists()
    )


def _unanswered(statement: Select[Any]) -> Select[Any]:
    """Оставляет вопросы, на которые в той же задаче нет ни одной записи `answer`.

    Ответов может быть несколько; открытым вопрос перестаёт быть после первого
    (TRK#133), поэтому здесь `NOT EXISTS`, а не подсчёт.
    """
    return statement.where(_no_answer())


# --- Факты записи для описи ----------------------------------------------------------


def _facts_json() -> ColumnElement[Any]:
    """Ограниченные по длине факты записи, вырезанные из нагрузки прямо в запросе.

    Вырезать надо здесь, а не после выборки: `payload` записи `section_changed` держит
    прежнее и новое значение раздела **целиком**, и выбрать его, чтобы тут же выбросить,
    значит тянуть из базы ровно то, ради отсутствия чего опись существует.

    Каждая ветвь берёт только то, что ограничено контрактом: значения перечислений,
    ключи, имена полей и участников, номера, признаки да/нет. Причина перехода сюда не
    попадает — она свободный текст, и в описи от неё остаётся лишь «была или нет».
    """
    payload = Entry.payload
    return case(
        (
            Entry.type == EntryType.STATUS_CHANGED,
            func.jsonb_build_object(
                "from_status",
                payload["from"],
                "to_status",
                payload["to"],
                "has_reason",
                payload["reason"].astext.is_not(None),
            ),
        ),
        (
            # `check_no` есть только у точечной правки проверки; у правки списка целиком
            # его в нагрузке нет, и в фактах он окажется пустым. Различать их надо именно
            # здесь: «переписали третью проверку» и «переписали весь список» задевают
            # разные вердикты (`app/domain/case.py`, `mark_outdated_verdicts`).
            Entry.type == EntryType.SECTION_CHANGED,
            func.jsonb_build_object("field", payload["field"], "check_no", payload["check_no"]),
        ),
        # Правка обвязки — только имя поля: проверки в обвязку не входят, и точечной
        # правки у неё не бывает.
        (
            Entry.type == EntryType.FIELD_CHANGED,
            func.jsonb_build_object("field", payload["field"]),
        ),
        (
            Entry.type == EntryType.ASSIGNEE_CHANGED,
            func.jsonb_build_object(
                "assignee_from", payload["before"], "assignee_to", payload["after"]
            ),
        ),
        (
            Entry.type.in_((EntryType.LINK_ADDED, EntryType.LINK_REMOVED)),
            func.jsonb_build_object(
                "link_kind",
                payload["kind"],
                # Другая сторона: ключ задачи в деле задачи, адрес области в деле области.
                "other_key",
                case((Entry.task_id.is_not(None), payload["other"]), else_=null()),
                "other_area",
                case((Entry.area_id.is_not(None), payload["other"]), else_=null()),
            ),
        ),
        (
            Entry.type == EntryType.QUESTION,
            func.jsonb_build_object(
                "addressees", payload["addressees"], "blocking", payload["blocking"]
            ),
        ),
        # Исход и заменивший вопрос — перечисление и номер: опись называет снятый вопрос
        # снятым, не читая тела. У ответа, подшитого до исхода, ключей нет, и здесь они
        # пусты; `answered` из пустоты делает разбор ниже (`answer_outcome`).
        (
            Entry.type == EntryType.ANSWER,
            func.jsonb_build_object(
                "question_no",
                payload["question_no"],
                "outcome",
                payload["outcome"],
                "replaced_by",
                payload["replaced_by"],
            ),
        ),
        (
            Entry.type == EntryType.VERDICT,
            func.jsonb_build_object("check_no", payload["check_no"], "outcome", payload["outcome"]),
        ),
        # Исход резолюции уезжает под тем же именем, что и исход вердикта: перечисления
        # у них разные, но разметка по `type` развела их по разным формам фактов, и одно
        # имя больше не может слиться с чужим набором значений.
        (
            Entry.type == EntryType.RESOLUTION,
            func.jsonb_build_object(
                "remark_no",
                payload["remark_no"],
                "outcome",
                payload["outcome"],
                "continuation_key",
                payload["task"],
            ),
        ),
        # Перенос — оба ключа: они коротки и называют оба проекта; причина остаётся в записи.
        (
            Entry.type == EntryType.MOVED,
            func.jsonb_build_object("from_key", payload["from_key"], "to_key", payload["to_key"]),
        ),
        # Предупреждение — пары «номер проверки и исход»: список не длиннее проверок задачи.
        (
            Entry.type == EntryType.WARNING,
            func.jsonb_build_object("checks", payload["checks"]),
        ),
        # Привязка задачи к обсуждению и её снятие — обе стороны: ключ и адрес коротки.
        (
            Entry.type.in_(ATTACHMENT_ENTRY_TYPES),
            func.jsonb_build_object(
                "task_key", payload["task"], "discussion", payload["discussion"]
            ),
        ),
        # Записи об атрибутах проекта — только имя: оно ограничено шаблоном, а значения и
        # причина — свободный текст и остаются в записи.
        (
            Entry.type.in_(ATTRIBUTE_ENTRY_TYPES),
            func.jsonb_build_object("name", payload["name"]),
        ),
        # Записи агента и человека: их заголовок пишет автор, и называть строку нечем,
        # кроме него самого.
        else_=text("'{}'::jsonb"),
    )


def _read_facts(entry_type: EntryType, raw: Any) -> EntryFacts:
    """Разбирает вырезанное в форму фактов этого типа записи.

    Форму выбирает тип, а не содержимое: чужого ключа в `raw` быть не может — набор
    задан выражением выше, а не тем, что кто-то положил в нагрузку. Тип, у которого
    ветви в выражении нет, попадает в `NoFacts`, и это не молчаливое «ничего не нашли»,
    а объявленная форма: тот же ответ даёт словарь `FACTS_BY_ENTRY_TYPE`, сплошность
    которого по `EntryType` стережёт тест.
    """
    values: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
    match entry_type:
        case EntryType.STATUS_CHANGED:
            return StatusChangedFacts(
                from_status=_as_enum(TaskStatus, values.get("from_status")),
                to_status=_as_enum(TaskStatus, values.get("to_status")),
                has_reason=values.get("has_reason"),
            )
        case EntryType.SECTION_CHANGED:
            return SectionChangedFacts(
                field=_as_enum(TaskField, values.get("field")),
                check_no=values.get("check_no"),
            )
        case EntryType.FIELD_CHANGED:
            return FieldChangedFacts(field=_as_enum(TaskField, values.get("field")))
        case EntryType.ASSIGNEE_CHANGED:
            return AssigneeChangedFacts(
                assignee_from=values.get("assignee_from"),
                assignee_to=values.get("assignee_to"),
            )
        case EntryType.LINK_ADDED | EntryType.LINK_REMOVED:
            return LinkFacts(
                type=entry_type,
                link_kind=_as_enum(LinkKind, values.get("link_kind"))
                or _as_enum(AreaLinkKind, values.get("link_kind")),
                other_key=values.get("other_key"),
                other_area=values.get("other_area"),
            )
        case EntryType.QUESTION:
            addressees = values.get("addressees")
            return QuestionFacts(
                addressees=None if addressees is None else tuple(str(n) for n in addressees),
                blocking=values.get("blocking"),
                options=_option_labels(values.get("options")),
            )
        case EntryType.ANSWER:
            return AnswerFacts(
                question_no=values.get("question_no"),
                outcome=answer_outcome(values),
                replaced_by=values.get("replaced_by"),
                relayed_from=values.get("relayed_from"),
                choice=values.get("choice"),
            )
        case EntryType.VERDICT:
            return VerdictFacts(
                check_no=values.get("check_no"),
                outcome=_as_enum(VerdictOutcome, values.get("outcome")),
            )
        case EntryType.RESOLUTION:
            return ResolutionFacts(
                remark_no=values.get("remark_no"),
                outcome=_as_enum(RemarkOutcome, values.get("outcome")),
                continuation_key=values.get("continuation_key"),
            )
        case EntryType.MOVED:
            return MovedFacts(from_key=values.get("from_key"), to_key=values.get("to_key"))
        case EntryType.WARNING:
            checks = _warning_checks(values.get("checks"))
            return WarningFacts(
                partial=_numbers_of(checks, VerdictOutcome.PARTIAL),
                unverifiable=_numbers_of(checks, VerdictOutcome.UNVERIFIABLE),
            )
        case (
            EntryType.ATTRIBUTE_CREATED | EntryType.ATTRIBUTE_CHANGED | EntryType.ATTRIBUTE_REMOVED
        ):
            return AttributeFacts(type=entry_type, name=values.get("name"))
        case EntryType.ATTACHED | EntryType.DETACHED:
            return AttachmentFacts(
                type=entry_type,
                task_key=values.get("task_key"),
                discussion=values.get("discussion"),
            )
        case _:
            return NoFacts(type=entry_type)


def _warning_checks(raw: Any) -> tuple[WarningCheck, ...] | None:
    """Пары предупреждения из нагрузки; пара с незнакомым исходом пропускается, а не роняет
    чтение — по той же причине, что у `_as_enum`."""
    if not isinstance(raw, list):
        return None
    checks: list[WarningCheck] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        outcome = _as_enum(VerdictOutcome, item.get("outcome"))
        check_no = item.get("check_no")
        if outcome is not None and isinstance(check_no, int):
            checks.append(WarningCheck(check_no=check_no, outcome=outcome))
    return tuple(checks)


def _numbers_of(
    checks: tuple[WarningCheck, ...] | None, outcome: VerdictOutcome
) -> tuple[int, ...] | None:
    """Номера проверок предупреждения с этим исходом; `None` — нагрузка не разобралась."""
    if checks is None:
        return None
    return tuple(item.check_no for item in checks if item.outcome is outcome)


def _option_labels(options: Any) -> tuple[str, ...] | None:
    """Метки вариантов ответа из нагрузки вопроса; вопрос без вариантов — `None`."""
    if not options:
        return None
    return tuple(str(option["label"]) for option in options)


def _as_enum(enum: Any, value: Any) -> Any:
    """Значение перечисления или `None`. Незнакомое значение — не повод падать при
    чтении: запись уже подшита, а перечисление могло смениться миграцией данных."""
    if value is None:
        return None
    try:
        return enum(value)
    except ValueError:
        return None
