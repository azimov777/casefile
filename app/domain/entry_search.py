"""Язык отбора записей дела: поля и их операторы (TRK-877).

Грамматика, разбор и коды отказов те же, что у `search_tasks` (`app/domain/query_language.py`,
`app/domain/search.py`): здесь только свой закрытый список полей записи и значения-перечень.
Второго парсера и второго набора кодов нет намеренно: агент учит один язык, а отказ читает
по тем же `invalid_search_query`, `search_field_unknown`, `search_operator_not_supported`,
`search_value_invalid`.

Пустого состояния у полей записи нет: у каждой записи есть тип, автор, номер, время и текст,
поэтому `empty()` отвергается как у полей задачи без пустого состояния.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from app.domain.search import (
    EXACT_OPERATORS,
    ORDERED_OPERATORS,
    TEXT_OPERATORS,
    TIME_OPERATORS,
    Junction,
    Operator,
)

__all__ = [
    "ENTRY_EXAMPLES",
    "ENTRY_FIELDS",
    "EntryField",
    "EntryFieldSpec",
    "EntryFilter",
    "EntryGroup",
    "EntryTerm",
    "entry_field_names",
    "entry_field_spec",
]


class EntryField(StrEnum):
    """Поле отбора записи дела. Набор закрыт: новое поле — новое решение, а не запроса."""

    TYPE = "type"
    AUTHOR = "author"
    NO = "no"
    AT = "at"
    TEXT = "text"
    IN_FORCE = "in_force"


class EntryValueKind(StrEnum):
    """Что означает значение поля: от этого зависят проверка и SQL."""

    ENTRY_TYPE = "entry_type"
    SIGNATURE = "signature"
    NUMBER = "number"
    TIMESTAMP = "timestamp"
    FULLTEXT = "fulltext"
    FLAG = "flag"


@dataclass(frozen=True, slots=True)
class EntryFieldSpec:
    """Описание поля отбора записи: значение и допустимые операторы."""

    field: EntryField
    kind: EntryValueKind
    operators: frozenset[Operator]


ENTRY_FIELDS: dict[EntryField, EntryFieldSpec] = {
    spec.field: spec
    for spec in (
        EntryFieldSpec(EntryField.TYPE, EntryValueKind.ENTRY_TYPE, EXACT_OPERATORS),
        # Подпись автора: строка, как исполнитель задачи, поэтому и подстрока осмысленна.
        EntryFieldSpec(EntryField.AUTHOR, EntryValueKind.SIGNATURE, TEXT_OPERATORS),
        EntryFieldSpec(EntryField.NO, EntryValueKind.NUMBER, ORDERED_OPERATORS),
        # Время записи: `at: >= "2026-11-30T00:00:00Z"` — вместо прежнего `since`.
        EntryFieldSpec(EntryField.AT, EntryValueKind.TIMESTAMP, TIME_OPERATORS),
        # Название и тело разом; равенство значит то же, что вхождение, как у задач.
        EntryFieldSpec(EntryField.TEXT, EntryValueKind.FULLTEXT, TEXT_OPERATORS),
        # Действующее решение или находка проекта и области; у дела задачи и обсуждения
        # записей со статусом нет, и поле там отвергается.
        EntryFieldSpec(
            EntryField.IN_FORCE, EntryValueKind.FLAG, frozenset({Operator.EQ, Operator.NE})
        ),
    )
}

#: Примеры из описания `query`: прогоняются разбором и разрешением в тесте.
ENTRY_EXAMPLES: tuple[str, ...] = (
    "type: decision and in_force: true",
    "type: in summary, finding and author: claude",
    'at: >= "2026-11-30T00:00:00Z" and text: ~ cursor',
)


def entry_field_spec(name: str) -> EntryFieldSpec | None:
    """Поле отбора записи по имени из запроса; `None` — такого поля нет."""
    try:
        return ENTRY_FIELDS[EntryField(name.strip().lower())]
    except ValueError:
        return None


def entry_field_names() -> list[str]:
    """Допустимые имена полей — то, что уезжает в `details.allowed` при отказе."""
    return sorted(field.value for field in ENTRY_FIELDS)


@dataclass(frozen=True, slots=True)
class EntryTerm:
    """Условие с разрешёнными значениями: член перечисления, подпись, число, время, флаг."""

    field: EntryField
    operator: Operator
    values: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class EntryGroup:
    """Группа разрешённых условий под связкой."""

    junction: Junction
    nodes: tuple[EntryTerm | EntryGroup, ...]


@dataclass(frozen=True, slots=True)
class EntryFilter:
    """Разрешённый отбор записей; `uses_in_force` говорит, нужен ли расчёт статусов."""

    root: EntryGroup
    uses_in_force: bool
