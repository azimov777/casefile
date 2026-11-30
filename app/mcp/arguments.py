"""Аргументы, общие для инструментов разных групп: ключ задачи, ключ проекта или адрес
области, страница, ключ повтора.

Описание аргумента — то, что модель читает о поле в `tools/list`: смысл, формат,
допустимые значения, как поле заполняется, на что влияет и каким кодом трекер откажет.
Всё, что относится к одному полю, стоит в описании поля, а не в описании инструмента.

Где объявлен аргумент, решает круг его пользователей: аргумент одного инструмента — в файле
инструмента (`app/mcp/tools/<группа>/<имя>.py`), общий для нескольких инструментов группы —
в `arguments.py` группы, общий для разных групп — здесь. Правила ниже действуют на все эти
места.

## Правила текста метадаты

Решение владельца TRK-140#8: скила в проекте нет, и правила работы с одним инструментом
(выбор типа записи, части сводки, `unmeasured`, исходы замечания и прочие строки таблицы
TRK-141#15–#17) живут в его метадате. Прежнее правило «дисциплину в описания не
переносить» (TRK-33, TRK-129) этим отменено. Как писать сам текст — TRK-140#18:

- язык — английский: описания инструментов, аргументов, вложенных моделей, полей ответа
  и перечислений в схеме;
- без повелительного наклонения, советов «делай / не делай», оценок, объяснений
  «because» и примеров ситуаций; правило записывается определением или условием;
- примеры — только формата (`TRK-42`, `TRK-42#12`, UUID, язык запросов);
- одно правило — у одного инструмента или поля; свойство всех записей («видна в ленте и
  человеку») стоит один раз в `instructions`.

Всё это стерегут `tests/test_mcp_metadata.py` по живому `tools/list` и README (раздел
`## Tools`).

Докстрока вложенной модели аргументов — её описание в схеме, то есть тоже метадата:
английская и короткая. Доводы разработчика стоят комментарием над классом.

## Границы значений: видимый предел только подсказка

Проверку формы делает домен, и его отказ приезжает агенту предметным кодом со списком
полей (`entry_fields_invalid`, `details.fields`), а не сообщением pydantic о нарушенной
схеме. Пустая часть сводки, отсечённая `min_length=1`, дала бы агенту ошибку валидации
аргументов вместо ответа «поле `blockers` обязательно» — то есть отобрала бы у него имя
поля, по которому он чинит вызов. Поэтому `Field(max_length=…)` в аргументах нет.

У записываемого свободного текста есть видимый предел S (решение `TRK/mcp#89`). Он стоит
в описании поля и в `maxLength` схемы, выведенном через `json_schema_extra` (`text_field`):
pydantic длину не проверяет и на S+1 не отказывает. Зону S…H = ⌊1,1·S⌋ и отказ выше H
держит `app/domain/write_limits.py`, его зовёт инструмент до записи. Claude Code схему не
проверяет (`TRK/mcp#86`), поэтому `maxLength` — подсказка модели, а граница — сервер.

## Перечисления

Типы перечислений берутся из `app/mcp/enums.py`, а не из домена напрямую: схема домена
несёт русскую докстроку класса (шапка того модуля).
"""

from typing import Annotated

from pydantic import Field
from pydantic.fields import FieldInfo

from app.db.pagination import MIN_PAGE_SIZE
from app.domain.idempotency import KEY_TTL
from app.domain.write_limits import TextLimit

# --- Пределы записываемого текста -----------------------------------------------------


def limit_phrase(limit: TextLimit) -> str:
    """Фраза о пределе для описания поля: число из константы, зона и пометка."""
    if limit.has_zone:
        return (
            f"up to {limit.soft} characters, 10 % more is filed and flagged `over_limit`, "
            "longer is refused (`too_long`)"
        )
    return f"up to {limit.soft} characters, longer is refused (`too_long`)"


def text_field(description: str, limit: TextLimit, **kwargs: object) -> FieldInfo:
    """Поле записываемого текста: предел в описании и в `maxLength` схемы, без проверки.

    `maxLength` кладётся в схему через `json_schema_extra`: `Field(max_length=…)` заставил
    бы pydantic отказать на S+1, а зону держит сервер после разбора аргументов.
    """
    return Field(
        description=f"{description}; {limit_phrase(limit)}",
        json_schema_extra={"maxLength": limit.soft},
        **kwargs,  # type: ignore[arg-type]
    )


# --- Адресация ------------------------------------------------------------------------

TaskKeyArg = Annotated[
    str,
    Field(
        description=(
            "Task key `PROJECT-N`, case-insensitive; a previous key of a moved task "
            "addresses it as well. An unknown key is refused with `task_not_found`"
        ),
        examples=["TRK-42"],
    ),
]
ProjectKeyArg = Annotated[
    str,
    Field(
        description=(
            "Project key, case-insensitive. An unknown key is refused with `project_not_found`"
        ),
        examples=["TRK"],
    ),
]

# Ключ проекта или адрес его области (TRK#57): инструменты, чьё действие у
# проекта и у области одно (чтение, правка карточки, архив, атрибуты, дело), принимают
# на месте ключа проекта и адрес. Отдельной аннотацией, а не новым описанием `ProjectKeyArg`:
# `create_task` и `move_task` принимают только проект.
CaseOwnerKeyArg = Annotated[
    str,
    Field(
        description="Project key or area address `PROJECT/key`, case-insensitive",
        examples=["TRK"],
    ),
]

# Обсуждение — сущность проекта без своих инструментов чтения и записи (решение `TRK#51`;
# образец — область, TRK-555): его дело читает `read_project_entries`, заметку подшивает
# `add_project_entry` по адресу. Отдельной аннотацией: остальные инструменты проекта
# адреса обсуждения не принимают — карточки, атрибутов и архива у него нет.
CaseAddressArg = Annotated[
    str,
    Field(
        description=(
            "Project key, area address `PROJECT/key` or discussion address `PROJECT~N`, "
            "case-insensitive"
        ),
        examples=["TRK"],
    ),
]

AreaAddressArg = Annotated[
    str,
    Field(
        description=(
            "Area address `PROJECT/key`, case-insensitive. An unknown one is refused "
            "with `area_not_found`"
        )
    ),
]

DiscussionAddressArg = Annotated[
    str,
    Field(
        description=(
            "Discussion address `PROJECT~N`, case-insensitive. An unknown one is refused "
            "with `discussion_not_found`"
        )
    ),
]

# --- Страницы -------------------------------------------------------------------------

LimitArg = Annotated[
    int | None,
    Field(
        description=(
            f"Page size, from {MIN_PAGE_SIZE} up to the maximum this tool names in its "
            "description; more is refused with `invalid_page_size` and `max` in `details`. "
            "Without a value, the installation's default page size"
        )
    ),
]
CursorArg = Annotated[
    str | None,
    Field(description="`next_cursor` of the previous page; without it, the first page"),
]

# --- Идемпотентность ------------------------------------------------------------------

IdempotencyKeyArg = Annotated[
    str | None,
    Field(
        description=(
            "Retry key chosen by the caller, e.g. a UUID. A repeat with the same key and "
            "the same arguments returns the first result and creates nothing; the same "
            "key with other arguments is refused with `idempotency_key_reused`. A key is "
            "bound to the caller's token and kept for "
            f"{int(KEY_TTL.total_seconds() // 3600)} hours"
        ),
        examples=["6b1f0c34-9b2e-4b0a-9a5f-3f1d6c8e0a11"],
    ),
]
