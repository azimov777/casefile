"""Общая часть инструментов «дело подряд» (TRK-848, TRK-876, TRK-877): `get_task_case` и
три последующих (`get_discussion_case`, `get_project_case`, `get_area_case`).

Запись дела подряд — `CaseEntryView`: то, что агент читает как ленту (номер, тип, автор,
время, заголовок, тело, нагрузка, ссылки), без полей, которые у всей страницы одни и те же
(ключ задачи) или нужны только журналу (`id`, `seq`, `action_id`). Страницы набираются по
бюджету знаков, как у `read_entries` (`entry_pages.py`): тело режется по H, обрезка
объявлена `body_truncated` и `body_length`, остаток читает `read_entries` с `body_from`.

Окно чтения — порядок, начало, курсор и отбор `query` — одно у всех восьми инструментов
дела (`app/services/case_window.py`); числа `total`, `shown`, `before`, `after` и курсоры
ответа считаются по записям, что вошли в страницу.
"""

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, JsonValue, SerializerFunctionWrapHandler, model_serializer

from app.mcp.enums import DecisionStatusSchema, EntryTypeSchema
from app.mcp.response_size import compact_json, length
from app.mcp.tools.case.entry_pages import EntryPageView, fit_entries
from app.mcp.tools.case.views import EntryView, RefView
from app.mcp.views import AttachedFileView, AuthorView

__all__ = ["WINDOW_RESERVE", "CaseEntryView", "case_entry", "fit_case", "header_reserve"]

#: Служебные поля окна: два курсора (до 200 знаков каждый) и четыре числа.
WINDOW_RESERVE = 600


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
    return WINDOW_RESERVE + length(compact_json(header))


def fit_case[RowT](
    rows: Sequence[RowT],
    make: Callable[[RowT], EntryView],
    *,
    reserve: int,
    trim_head: bool,
) -> list[CaseEntryView]:
    """Записи окна, что вошли в бюджет знаков, в виде ленты, в порядке показа."""
    shown, _ = fit_entries(rows, make, reserve=reserve, newest=trim_head, shape=case_entry)
    return [case_entry(view) for view in shown]
