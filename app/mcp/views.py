"""Данные, которые инструмент отдаёт агенту: формы, общие для разных групп, и правила всех форм.

Здесь — автор, проект строкой и страница выдачи. Форма ответа одного инструмента стоит в
его файле (`app/mcp/tools/<группа>/<имя>.py`), общая для нескольких инструментов группы —
в `views.py` группы. Доводы ниже относятся ко всем этим местам.

Каждое представление — модель pydantic, и она же объявляет форму ответа инструмента.
SDK строит из возвращаемого типа `outputSchema`, кладёт её в `tools/list` и сам
сворачивает результат в `structured_content`. Значит форму ответа модель читает **до**
вызова, а не выводит из ответа задним числом, и опечатка в имени поля ловится там же,
где живёт поле, а не сравнением с REST в конце прогона.

Из этого же следует, чего здесь делать не надо. `datetime` не приводится к строке
руками: это сделает сериализатор pydantic, и сделает так же, как у REST
(`2026-09-04T10:00:00Z`, а не `...+00:00`) — «поле в поле» держится именно на нём.
Перечисления объявлены доменными типами, а не строками: значение на проводе то же
самое, но в схеме появляется список допустимого, и агент видит его до вызова.

## Почему модели живут здесь, а не берутся из `api`

`mcp` не имеет права зависеть от `api` (TRK#215): расхождение интерфейсов
проект ловит тем, что оба зовут одни сценарии, а не тем, что делят схемы ответов. Общая
модель ответа связала бы их сильнее, чем нужно, и правка ради интерфейса человека
поехала бы к агенту сама. Поэтому имена и смысл полей здесь повторяют
`app/api/schemas/`, а удерживает их вместе тест `tests/test_mcp_tools.py`, сравнивающий
пакет преемника из MCP с ответом REST.

Повторение при этом не бесплатно, и цена названа осознанно: два места правятся вместе, а
несовпадение ловит тест. Обратное — одна схема на два интерфейса — стоило бы дороже:
ответ REST длиннее (`id`, счётчики, времена правки), и агент платил бы за него контекстом
на каждом вызове.

## Почему для этого не нужен агентный фреймворк

Соблазн взять `pydantic-ai` проверен и отвергнут (`TRK-17`). Он решает другую задачу:
это агентный рантайм, и его часть про MCP — **клиент** (подключение чужих серверов как
инструментов агента) плюс приём «агент внутри инструмента». Инструменты сервера в его
примерах объявляются тем же SDK, а типы даёт pydantic — то есть ровно то, что здесь уже
стоит. Тянуть его значило бы добавить рантайм для вызова моделей в бэкенд, который
моделей не зовёт.

## Что совпадает с REST, а что нарочно короче

Пакет преемника (`task_package`) совпадает **целиком**: это вход агента в задачу, и
терять в нём поля нельзя. Справочные представления — проект и участник — короче: агенту
нужен контекст, а не строка реестра, и `id`, времена правки и подпись заводившего съели
бы контекст, ничего не добавив к решению.

## Почему ответ изменяющего инструмента короче пакета преемника

`transition`, `update_task` и `create_task` отвечают `mutation` — четырьмя полями вместо
карточки. Это продолжение того же правила, и разница здесь не в объёме, а в том, **кто
уже знает содержимое**.

Агент приходит к изменению из `get_task`: описание, пять разделов и список проверок он
прочитал и держит в контексте. Вернуть их снова значит взять с него плату второй раз за
то же самое, и цена растёт с числом переходов: у задачи, идущей `backlog → open →
in_progress → done`, карточка приезжала четыре раза. Замер на живой сессии показал
задачу, чьи разделы приехали восемь раз.

Поэтому в коротком ответе остаётся ровно то, чего агент **не мог знать заранее**: новая
версия (без неё следующий `update_task` упрётся в `version_conflict`), новый статус (его
выбрал не только вызывающий, но и таблица переходов) и номера подшитых записей (их
выдаёт база). Ключ повторяется, потому что ответ должен читаться сам по себе. Всё
остальное агент прислал сам либо уже видел.

У `create_task` причина другая, а вывод тот же. Агент не читал новую задачу — она только
что появилась; он **сам прислал** всё, из чего она собрана: название, описание и пять
разделов приезжали обратно тем же текстом. При декомпозиции на десять детей это десять
карточек в контексте, каждая из которых уже там есть. Ключ здесь не повторение, а
единственное настоящее новое знание: его выдал трекер, и адресовать следующий вызов
иначе нечем. Статус остаётся, хотя он всегда `backlog`: ответ должен читаться сам по
себе, не требуя помнить, куда создание кладёт задачу.

Шесть подшивающих инструментов (`add_summary`, `add_entry`, `ask`, `answer`, `resolve`,
`add_verdict`) отвечают `appended_entry` по той же причине, что `create_task`: агент сам
прислал всё, из чего запись собрана. Цена только выше. Запись целиком — это `body`,
`payload`, `refs` и `type`, приехавшие аргументами того же вызова: сводка возвращала
обратно те же четыре части, `add_entry` с разбором решения — килобайты. Дисциплина
требует подшивать часто, и полный ответ облагал её налогом в размер подшитого: за сессию
с десятью сводками это десять сводок в контексте второй раз.

Остаётся то, чего агент не знал, **и** чем он делает следующий ход: `no` (им адресуют
`answer`, `resolve` и ссылки `TRK-42#12`), `seq` (курсор ленты для `wait_journal`),
`created_at` и подпись автора — её трекер нормализует. `id` не остаётся, хотя агент его
тоже не знал: адресация в MCP идёт парой «ключ и номер», и UUID был бы неизвестным, ходить
которым некуда.

Заголовок в ответе — всегда заголовок записи таким, каким он лёг в дело. У сводки, ответа,
вердикта и резолюции заголовок не принимается вовсе: его собирает трекер
(`app/domain/case.py`, `_derive_title`), и у сводки собирает с потерями — первая непустая
строка `done`, обрезанная по границе слова; агент видит ровно ту строку, которую преемник
прочтёт в описи. Там, где заголовок прислал агент, в ответе стоит присланный: `null`
читали как «заголовок не сохранился» (TRK-627, TRK-678). Это эхо, и стоит оно в размере
ответа заголовка — до 255 знаков.

Ответ закрытия (`close_task`) собран из этих же двух правил и ничего к ним не
добавляет: короткая мутация задачи — ключ, новый статус, новая версия — плюс строка на
каждую подшитую запись тем же `AppendedEntryView`. Записей в нём столько, сколько
подшил вызов, и весь разброс его размера сидит в одном месте — в заголовке сводки,
который трекер вывел из `done` (`TRK/mcp#22`).

Второго, полного режима у этих инструментов нет намеренно: параметр вроде `fields` дал бы
два поведения, из которых проверяется одно. Кому нужна карточка целиком — зовёт
`get_task`, запись целиком — `read_entries`, и это сказано один раз, в описании формы
ответа (`AppendedEntryView`, `ProjectKeyView`, `ParticipantNameView`), а не в описании каждого
инструмента (TRK-145).

Докстрока модели представления — её описание в `outputSchema`, то есть метадата:
английская и короткая (TRK-140#18). Доводы разработчика стоят комментарием над классом.
Перечисления берутся из `app/mcp/enums.py`: у доменных в схеме русская докстрока.

Ответы этих инструментов при этом хранятся ключом идемпотентности, и повтор отдаёт
**сохранённое**, а не пересобранное (`app/services/idempotency.py`): сутки после правки
в таблице лежат ответы обеих форм, и на вчерашний вызов придёт вчерашняя карточка или
вчерашняя запись целиком. Это не переходный режим в коде, а свойство хранилища, и
кончается оно само — `KEY_TTL`. Разбирать старую форму при этом никто не обязан и кода
под неё нет: сохранённый ответ поднимает та же модель, что и новый, лишние поля она
отбрасывает, а недостающих у неё нет — прежняя запись была длиннее короткой, не короче.
Расхождение остаётся ровно одно: у вчерашней `add_entry` в поле `title` приедет `null`,
а не присланный заголовок.

REST этого правила не знает и знать не должен: там потребитель другой — интерфейс,
который перерисовывает карточку после каждого действия и ходит за ней в ту же секунду.
"""

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, SerializerFunctionWrapHandler, model_serializer

from app.db.models.project import Project
from app.domain.authors import Author
from app.domain.files import FileCard
from app.domain.write_limits import OverLimit
from app.mcp.enums import AuthorKindSchema


class AuthorView(BaseModel):
    """Who acted: kind and signature. The tracker itself has no signature."""

    kind: AuthorKindSchema
    signature: str | None


class OverLimitView(BaseModel):
    """A field filed longer than its limit but within the 10 % margin."""

    field: str = Field(description="Argument name, `entries[0].title` for a nested one")
    length: int = Field(description="Characters filed")
    limit: int = Field(description="The limit in the field's description")
    over: int = Field(description="`length` minus `limit`")


# Пометка о записанном превышении (решение `TRK/mcp#89`). Поле одно на все подшивающие
# инструменты, поэтому оно живёт в базовой модели ответа, а не копируется в каждую: группа,
# которая подключает свои поля к пределам (`TRK-874`), наследует эту модель и ничего не
# переписывает. Пустое поле из ответа убрано, как `deleted_at` живого файла: пометка бывает
# редко, и пустой ключ был бы шумом в каждом ответе. Поле с умолчанием — повтор вчерашнего
# вызова поднимается этой же моделью (`TRK/mcp#21`).
class OverLimitMarked(BaseModel):
    """Base of a write response: `over_limit` appears only when a field exceeded its limit."""

    over_limit: list[OverLimitView] = Field(
        default_factory=list,
        description="Fields filed over their limit, stored as sent; absent when none is",
    )

    @model_serializer(mode="wrap")
    def _over_limit_only_when_present(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """Убирает пустой `over_limit` и ставит непустой последним."""
        dumped: dict[str, Any] = handler(self)
        marks = dumped.pop("over_limit", None)
        if marks:
            dumped["over_limit"] = marks
        return dumped


def over_limit_views(marks: Iterable[OverLimit]) -> list[OverLimitView]:
    """Пометки домена — для поля `over_limit` ответа."""
    return [
        OverLimitView(field=item.field, length=item.length, limit=item.limit, over=item.over)
        for item in marks
    ]


def author(value: Author) -> AuthorView:
    """Кто сделал действие: род и подпись. У самого трекера подписи нет."""
    return AuthorView(kind=value.kind, signature=value.signature)


# Файл, приложенный к записи дела: общая форма инструментов дела и группы файлов. Без
# проекта, контрольной суммы, счётчиков и отметок открытия — запись показывает, какой файл
# приложен, а не его историю; полную карточку несёт `list_files`. Удалённый файл — надгробие:
# имя, тип и размер остаются, `deleted_at` называет время, у живого поля нет вовсе; кто удалил —
# в карточке (`list_files` с `include_deleted`). Авторы в файлах — подписью строкой, без
# вложенной модели: каждая вложенная модель в схеме стоит около ста токенов в каждом
# инструменте, чей ответ её несёт (`TRK/mcp#68`).
class AttachedFileView(BaseModel):
    """File attached to an entry; once deleted only its tombstone remains, with `deleted_at`."""

    id: str
    name: str
    mime_type: str
    size_bytes: int
    deleted_at: datetime | None = None

    @model_serializer(mode="wrap")
    def _tombstone_only_when_deleted(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """Убирает `deleted_at` у живого файла: пустой ключ — шум в каждом вложении."""
        dumped: dict[str, Any] = handler(self)
        if dumped.get("deleted_at") is None:
            dumped.pop("deleted_at", None)
        return dumped


def signature(value: Author | None) -> str | None:
    """Подпись автора строкой; у самого трекера её нет."""
    return None if value is None else value.signature


def attached_file(card: FileCard) -> AttachedFileView:
    """Вложение записи: живой файл или надгробие."""
    return AttachedFileView(
        id=str(card.id),
        name=card.name,
        mime_type=card.mime_type,
        size_bytes=card.size_bytes,
        deleted_at=card.deleted_at,
    )


class ProjectRefView(BaseModel):
    """Project in one line: key and title."""

    key: str
    title: str


def project_ref(project: Project) -> ProjectRefView:
    """Проект одной строкой: ключ и название. Описание несёт `get_project`.

    Одно представление на строку `search_tasks` и основа строки `list_projects`: проект,
    названный коротко, обязан выглядеть одинаково везде, где он не главный предмет ответа.
    Карточка задачи дополняет его описанием (`TaskProjectView`,
    `app/mcp/tools/tasks/views.py`), список проектов — временем архива (`ProjectRowView`,
    `app/mcp/tools/registries/list_projects.py`).
    """
    return ProjectRefView(key=project.key, title=project.title)


# Страница выдачи. Форма одна у всех инструментов, которые её отдают.
class PageView[ItemT](BaseModel):
    """One page of results."""

    items: list[ItemT]
    next_cursor: str | None = Field(
        description=(
            "Cursor of the next page, sent back as `cursor`; `null` means this page is the last one"
        )
    )


class CountedPageView[ItemT](PageView[ItemT]):
    """One page of results and the number of all results of the selection."""

    total: int = Field(
        description=(
            "Number of all entries the selection matches at the moment of reading, "
            "whatever the page shows; entries filed later come after the last number"
        )
    )


class PositionView(BaseModel):
    """Where a page stands in the selection: counts and cursors, in the order shown."""

    total: int = Field(description="How many entries match the selection at the moment of reading")
    shown: int = Field(description="How many entries this page holds")
    before: int = Field(description="How many matching entries come before this page")
    after: int = Field(description="How many matching entries come after this page")
    next_cursor: str | None = Field(
        description=(
            "Cursor of the page after this one, sent back as `cursor` with the same other "
            "arguments; `null` means this page is the last one, and `after` is 0"
        )
    )
    prev_cursor: str | None = Field(
        description="Cursor of the page before this one; `null` only when `before` is 0"
    )


class WindowView[ItemT](PositionView):
    """A page of entries and its place in the selection."""

    items: list[ItemT]


def position_fields(place: Any) -> dict[str, Any]:
    """Числа и курсоры страницы (`app.services.case_window.Position`) полями ответа."""
    return {
        "total": place.total,
        "shown": place.shown,
        "before": place.before,
        "after": place.after,
        "next_cursor": place.next_cursor,
        "prev_cursor": place.prev_cursor,
    }


def page[ItemT](items: Iterable[ItemT], *, next_cursor: str | None) -> PageView[ItemT]:
    """Страница выдачи. Форма одна у всех инструментов, которые её отдают.

    `next_cursor` пуст — дальше ничего нет. Отдельного признака «есть ещё» здесь нет
    намеренно: два поля об одном и том же однажды разойдутся, а у REST он существует
    ради интерфейса, который рисует кнопку.

    Чем страница наполнена, объявляет инструмент своим возвращаемым типом
    (`PageView[EntryView]`), и по нему же SDK строит схему результата.
    """
    return PageView(items=list(items), next_cursor=next_cursor)
