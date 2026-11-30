"""Общая часть инструментов «дело подряд» (TRK-848, решение TRK~48#5): `get_task_case` и
три последующих (`get_discussion_case`, `get_project_case`, `get_area_case`, TRK-876).

Запись дела подряд — `CaseEntryView`: то, что агент читает как ленту (номер, тип, автор,
время, заголовок, тело, нагрузка, ссылки), без полей, которые у всей страницы одни и те же
(ключ задачи) или нужны только журналу (`id`, `seq`, `action_id`). Страницы набираются по
бюджету знаков, как у `read_entries` (`entry_pages.py`): тело режется по H, обрезка
объявлена `body_truncated` и `body_length`, остаток читает `read_entries` с `body_from`.

Порядок: по умолчанию от старых к новым, `next_cursor` ведёт к более новым. С `last: N`
страница — последние N записей по возрастанию номера, `next_cursor` ведёт к более старым.
`since` оставляет записи не раньше даты и годится в обоих порядках; вместе с `next_cursor`
его присылают снова.
"""

import uuid
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, Field, JsonValue, SerializerFunctionWrapHandler, model_serializer

from app.db.pagination import MAX_PAGE_SIZE, MIN_PAGE_SIZE, encode_sort_cursor
from app.mcp.enums import DecisionStatusSchema, EntryTypeSchema
from app.mcp.response_size import compact_json, length
from app.mcp.tools.case.entry_pages import PAGE_RESERVE, EntryPageView, entries_page
from app.mcp.tools.case.views import EntryView, RefView
from app.mcp.views import AttachedFileView, AuthorView, PageView

__all__ = [
    "CASE_ORDER_NOTE",
    "CaseEntryView",
    "LastArg",
    "SinceArg",
    "case_entry",
    "case_page",
    "header_reserve",
]

LastArg = Annotated[
    int | None,
    Field(
        ge=MIN_PAGE_SIZE,
        le=MAX_PAGE_SIZE,
        description=(
            "The latest entries first: a page of the last N entries, in the order of their "
            "numbers, and `next_cursor` leads to older ones. Takes the place of `limit`, "
            f"from {MIN_PAGE_SIZE} to {MAX_PAGE_SIZE}; the next pages go with the same `last`"
        ),
    ),
]

SinceArg = Annotated[
    datetime | None,
    Field(
        description=(
            "Only entries filed at or after this moment, ISO 8601 with a time zone, e.g. "
            "`2026-11-30T00:00:00Z`; the next pages go with the same `since`"
        ),
    ),
]

#: Фраза о порядке для описаний инструментов «дело подряд»: одна на все четыре.
CASE_ORDER_NOTE = (
    "Entries come one after another from the oldest to the newest, and `next_cursor` leads "
    "to newer ones; `last` turns it round, and `since` keeps the entries from a date on"
)


class CaseEntryView(BaseModel):
    """Entry of a case in the order of reading."""

    no: int
    type: EntryTypeSchema
    author: AuthorView
    created_at: datetime
    title: str
    body: str
    payload: dict[str, JsonValue]
    refs: list[RefView]
    body_truncated: bool | None = Field(
        default=None,
        description="Present and `true` only when `body` is cut; `read_entries` gives the rest",
    )
    body_length: int | None = Field(
        default=None, description="Full length of the stored body; present when `body` is cut"
    )
    payload_truncated: bool | None = None
    refs_truncated: bool | None = None
    status: DecisionStatusSchema | None = Field(
        default=None,
        description=(
            "Present only on a `decision` or `finding` of a project's or an area's case: "
            "`in_force`, `superseded` by a later entry, or `rejected` or `removed` by a human"
        ),
    )
    superseded_by: int | None = Field(
        default=None,
        description=(
            "Present with `status`: the number of the entry that superseded this one; "
            "`null` while in force"
        ),
    )
    files: list[AttachedFileView] | None = None
    lifted_by: list[RefView] | None = None

    @model_serializer(mode="wrap")
    def _present_only_where_set(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Признаки обрезки, вложения и подъём — только у записи, где они есть."""
        dumped: dict[str, Any] = handler(self)
        for name in (
            "body_truncated",
            "body_length",
            "payload_truncated",
            "refs_truncated",
            "files",
            "lifted_by",
        ):
            if dumped.get(name) is None:
                dumped.pop(name, None)
        if self.status is None:  # `superseded_by: null` значим только вместе со статусом
            dumped.pop("status", None)
            dumped.pop("superseded_by", None)
        return dumped


def case_entry(view: EntryPageView) -> CaseEntryView:
    """Запись страницы в виде ленты."""
    data = {name: getattr(view, name) for name in CaseEntryView.model_fields}
    return CaseEntryView(**data)


def header_reserve(header: BaseModel) -> int:
    """Знаков, которые страница отдаёт под шапку: служебные поля плюс сама шапка."""
    return PAGE_RESERVE + length(compact_json(header))


def case_page[RowT](
    rows: Sequence[RowT],
    make: Callable[[RowT], EntryView],
    *,
    service_cursor: str | None,
    reserve: int,
    newest: bool,
) -> PageView[CaseEntryView]:
    """Страница ленты по бюджету знаков; `newest` — страница с конца дела."""
    return entries_page(
        rows,
        make,
        service_cursor=service_cursor,
        cursor_key=lambda view: view.no,
        reserve=reserve,
        newest=newest,
        cursor_of=(
            (lambda view: encode_sort_cursor([view.no, 0], uuid.UUID(view.id))) if newest else None
        ),
        shape=case_entry,
    )
