"""Отбор записей дела в SQL (TRK-877): разрешённый отбор → условие на `entries`.

Операторы и их смысл те же, что у задач (`app/db/repositories/search.py`): отрицание
захватывает пустое, равенство по тексту значит вхождение, сравнения идут по порядку.
"""

from collections.abc import Collection

from sqlalchemy import ColumnElement, and_, false, not_, or_

from app.db.models.entry import Entry
from app.db.repositories.search import _scalar, _text
from app.db.sql import ilike_contains
from app.domain.case import REPLACEABLE_ENTRY_TYPES
from app.domain.entry_search import EntryField, EntryFilter, EntryGroup, EntryTerm
from app.domain.search import NEGATIVE_OPERATORS, Junction, Operator

__all__ = ["compile_entry_filter", "standing_condition"]


def compile_entry_filter(
    entry_filter: EntryFilter, *, not_in_force: Collection[int] = ()
) -> ColumnElement[bool]:
    """Условие на запись. `not_in_force` — номера заменённых и снятых записей дела."""
    return _node(entry_filter.root, frozenset(not_in_force))


def _node(node: EntryTerm | EntryGroup, not_in_force: frozenset[int]) -> ColumnElement[bool]:
    if isinstance(node, EntryGroup):
        parts = [_node(child, not_in_force) for child in node.nodes]
        return and_(*parts) if node.junction is Junction.AND else or_(*parts)
    match node.field:
        case EntryField.TYPE:
            return _scalar(Entry.type, node.operator, node.values)
        case EntryField.AUTHOR:
            return _text(Entry.created_by_signature, node.operator, node.values)
        case EntryField.NO:
            return _scalar(Entry.no, node.operator, node.values)
        case EntryField.AT:
            return _scalar(Entry.created_at, node.operator, node.values)
        case EntryField.TEXT:
            matching = or_(
                *(
                    or_(ilike_contains(Entry.title, value), ilike_contains(Entry.body, value))
                    for value in node.values
                )
            )
            return not_(matching) if node.operator in NEGATIVE_OPERATORS else matching
        case _:
            wanted = node.values[0]
            standing = standing_condition(not_in_force, wanted)
            return not_(standing) if node.operator is Operator.NE else standing


def standing_condition(not_in_force: Collection[int], wanted: bool) -> ColumnElement[bool]:
    """`in_force: true` — решение или находка, не заменённые и не снятые; `false` — они."""
    if not wanted:
        return Entry.no.in_(sorted(not_in_force)) if not_in_force else false()
    in_force = Entry.type.in_(sorted(REPLACEABLE_ENTRY_TYPES))
    if not_in_force:
        in_force = and_(in_force, Entry.no.not_in(sorted(not_in_force)))
    return in_force
