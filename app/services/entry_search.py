"""Отбор записей дела строкой запроса (TRK-877): разбор и разрешение значений.

Язык и разбор — те же, что у `search_tasks` (`app/domain/query_language.py`); значения
проверяются теми же правилами (`app/services/search.py`): отказ несёт те же коды и тот же
`details`. Здесь только свой список полей записи (`app/domain/entry_search.py`). База не
нужна: значения записи — тип, подпись, число, время, слово — не ссылаются на другие объекты.
"""

from typing import Any

from app.domain.case import EntryType
from app.domain.entry_search import (
    EntryField,
    EntryFieldSpec,
    EntryFilter,
    EntryGroup,
    EntryTerm,
    EntryValueKind,
    entry_field_names,
    entry_field_spec,
)
from app.domain.errors import (
    SearchFieldUnknownError,
    SearchOperatorNotSupportedError,
    SearchValueInvalidError,
)
from app.domain.query_language import parse_query
from app.domain.search import (
    SINGLE_VALUE_OPERATORS,
    Condition,
    Group,
    Node,
    Operator,
    SearchValue,
    is_empty_marker,
)
from app.services.search import _count, _enum_value, _flag, _text, _timestamp

__all__ = ["resolve_entry_query"]

#: Отказ полю, которого у этого дела нет: статусов в деле задачи и обсуждения не бывает.
_IN_FORCE_HINT = "`in_force` filters the decisions and findings of a project's or an area's case"


def resolve_entry_query(text: str | None, *, supports_in_force: bool) -> EntryFilter | None:
    """Строка запроса → разрешённый отбор записей; пустая строка — отбора нет (`None`).

    `supports_in_force` — есть ли у дела статусы записей (проект и область): у остальных
    поле `in_force` отвергается как неизвестное, а не молча ничего не находит.
    """
    if text is None or not text.strip():
        return None
    parsed = parse_query(text, field_names=entry_field_names())
    if parsed.root is None:
        return None
    root = _node(parsed.root, supports_in_force=supports_in_force)
    assert isinstance(root, EntryGroup)
    return EntryFilter(root=root, uses_in_force=_uses_in_force(root))


def _uses_in_force(node: EntryTerm | EntryGroup) -> bool:
    if isinstance(node, EntryGroup):
        return any(_uses_in_force(child) for child in node.nodes)
    return node.field is EntryField.IN_FORCE


def _node(node: Node, *, supports_in_force: bool) -> EntryTerm | EntryGroup:
    if isinstance(node, Group):
        return EntryGroup(
            junction=node.junction,
            nodes=tuple(_node(child, supports_in_force=supports_in_force) for child in node.nodes),
        )
    return _condition(node, supports_in_force=supports_in_force)


def _condition(condition: Condition, *, supports_in_force: bool) -> EntryTerm:
    spec = entry_field_spec(condition.name)
    if spec is None or (spec.field is EntryField.IN_FORCE and not supports_in_force):
        details: dict[str, Any] = {
            "field": condition.name,
            "position": condition.position,
            "reason": "unknown_field",
            "allowed": [
                name
                for name in entry_field_names()
                if supports_in_force or name != EntryField.IN_FORCE
            ],
        }
        if spec is not None:
            details["hint"] = _IN_FORCE_HINT
        raise SearchFieldUnknownError(details=details)
    _ensure_operator(condition, spec)
    values = [_resolve_value(condition, spec, value) for value in condition.values]
    if condition.operator in SINGLE_VALUE_OPERATORS and len(values) != 1:
        raise SearchValueInvalidError(
            details={
                "field": condition.name,
                "position": condition.position,
                "reason": "single_value_required",
                "operator": condition.operator.value,
                "got": len(values),
            },
        )
    return EntryTerm(field=spec.field, operator=condition.operator, values=tuple(values))


def _ensure_operator(condition: Condition, spec: EntryFieldSpec) -> None:
    if condition.operator in spec.operators:
        return
    details: dict[str, Any] = {
        "field": condition.name,
        "position": condition.position,
        "operator": condition.operator.value,
        "allowed": sorted(operator.value for operator in spec.operators),
    }
    if condition.operator in (Operator.CONTAINS, Operator.NOT_CONTAINS):
        details["hint"] = "`~` and `!~` work on `text` and `author`; here use `=` or `in`"
    raise SearchOperatorNotSupportedError(details=details)


def _resolve_value(condition: Condition, spec: EntryFieldSpec, value: SearchValue) -> Any:
    if is_empty_marker(value):
        raise SearchValueInvalidError(
            details={
                "field": condition.name,
                "position": value.position,
                "reason": "empty_not_supported",
                "hint": "this field always has a value",
            },
        )
    match spec.kind:
        case EntryValueKind.ENTRY_TYPE:
            return _enum_value(condition, value, EntryType)
        case EntryValueKind.SIGNATURE:
            return _text(condition, value).strip().lower()
        case EntryValueKind.NUMBER:
            return _count(condition, value)
        case EntryValueKind.TIMESTAMP:
            return _timestamp(condition, value)
        case EntryValueKind.FLAG:
            return _flag(condition, value)
        case _:
            return _text(condition, value)
