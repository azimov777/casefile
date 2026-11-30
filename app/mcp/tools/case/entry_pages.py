"""Страница записей дела для `read_entries`, `read_project_entries` и `wait_journal`
(TRK-808, программа TRK-804): не длиннее `RESPONSE_LIMIT` при любом `limit` и любых
допустимых данных.

Вид страницы — П2 решения `TRK/mcp#85` (раздел 4): записей не больше `limit`, а страница
кончается перед записью, с которой ответ вышел бы за бюджет `RESPONSE_LIMIT` минус служебные
поля. Страница может нести меньше `limit` записей, и это не конец: конец — только
`next_cursor: null`. Первая запись страницы приходит всегда.

Тело записи на чтении режется по `ENTRY_BODY.hard` (H = 6 600, `TRK/mcp#89`): новые записи
агента короче, режутся прежние (до 65 536) и тексты, написанные человеком через REST.
Обрезка объявлена рядом: `body_truncated` и `body_length`; остаток читает `body_from` у
`read_entries` и `read_project_entries`. Если и обрезанная запись одна не влезает в бюджет
(нагрузка и ссылки прежних записей длиннее норм записи), её тексты режутся ещё короче
по ступеням `SHRINK_STEPS`, и об этом говорят `payload_truncated` и `refs_truncated`.

`EntryView` общий с `get_task` (сводка), поэтому поля обрезки живут в его наследнике: ответ
`get_task` от этой правки не меняется.
"""

import uuid
from collections.abc import Callable, Sequence
from typing import Any

from pydantic import Field, JsonValue, SerializerFunctionWrapHandler, model_serializer

from app.db.pagination import encode_sort_cursor
from app.domain.write_limits import ENTRY_BODY
from app.mcp.response_size import RESPONSE_LIMIT, compact_json, length
from app.mcp.tools.case.views import EntryView
from app.mcp.views import PageView, page

__all__ = ["PAGE_RESERVE", "EntryPageView", "entries_page", "fit_entries", "page_entry"]

#: Служебные поля страницы: `next_cursor` (до ≈ 100 знаков), у ленты ещё `head`.
PAGE_RESERVE = 300

#: Предел тела на чтении: H предела записи агента (`TRK/mcp#89`).
BODY_LIMIT = ENTRY_BODY.hard

#: Ступени, на которые режется одна запись, не влезшая в бюджет страницы: предел знаков на
#: тело, строку нагрузки и ссылку.
SHRINK_STEPS = (2_000, 500, 100)


class EntryPageView(EntryView):
    """Case entry in full, as `read_entries`, `read_project_entries` and `wait_journal` show it."""

    body_truncated: bool | None = Field(
        default=None,
        description=(
            f"Present and `true` only when `body` is cut: it is at most {BODY_LIMIT} "
            "characters, and more of the stored body follows. The rest is read with "
            "`body_from`"
        ),
    )
    body_length: int | None = Field(
        default=None,
        description=(
            "Full length of the stored body in characters; present when `body` is cut or "
            "starts at `body_from`"
        ),
    )
    payload_truncated: bool | None = Field(
        default=None,
        description=(
            "Present and `true` only when the entry alone did not fit the page and the "
            "strings of `payload` were cut shorter; the cut text is not readable further"
        ),
    )
    refs_truncated: bool | None = Field(
        default=None,
        description=(
            "Present and `true` only in the same case as `payload_truncated`: a long `ref` was cut"
        ),
    )

    @model_serializer(mode="wrap")
    def _standing_only_where_it_has_meaning(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """Правило `EntryView` и признаки обрезки только там, где запись обрезана.

        Имя то же, что у сериализатора родителя: так наследник заменяет его, а не добавляет
        второй.
        """
        dumped = self._prune(handler(self))
        for name in ("body_truncated", "body_length", "payload_truncated", "refs_truncated"):
            if dumped.get(name) is None:
                dumped.pop(name, None)
        return dumped


def _clip_json(value: JsonValue, limit: int) -> tuple[JsonValue, bool]:
    """Строки значения не длиннее `limit` знаков; второй элемент — резали ли."""
    if isinstance(value, str):
        return (value[:limit], True) if len(value) > limit else (value, False)
    if isinstance(value, list):
        pairs = [_clip_json(item, limit) for item in value]
        return [item for item, _ in pairs], any(cut for _, cut in pairs)
    if isinstance(value, dict):
        named = {name: _clip_json(item, limit) for name, item in value.items()}
        return {name: item for name, (item, _) in named.items()}, any(
            cut for _, cut in named.values()
        )
    return value, False


def page_entry(base: EntryView, *, body_from: int = 0, step: int | None = None) -> EntryPageView:
    """Запись страницы: тело с `body_from` и не длиннее H, а при `step` ещё и нагрузка со
    ссылками не длиннее `step` (одна запись, не влезшая в бюджет)."""
    data = {name: getattr(base, name) for name in EntryView.model_fields}
    body = base.body
    limit = BODY_LIMIT if step is None else min(BODY_LIMIT, step)
    shown = body[body_from : body_from + limit]
    if body_from > 0 or len(body) > body_from + limit:
        data["body"] = shown
        data["body_length"] = len(body)
        if len(body) > body_from + limit:
            data["body_truncated"] = True
    if step is not None:
        payload, payload_cut = _clip_json(base.payload, step)
        data["payload"] = payload
        data["payload_truncated"] = True if payload_cut else None
        refs = [
            ref.model_copy(update={"ref": ref.ref[:step]}) if len(ref.ref) > step else ref
            for ref in base.refs
        ]
        data["refs"] = refs
        data["refs_truncated"] = True if any(len(r.ref) > step for r in base.refs) else None
    return EntryPageView(**data)


def _size(view: Any) -> int:
    """Знаков записи в ответе вместе с запятой."""
    return length(compact_json(view)) + 1


def fit_entries[RowT](
    rows: Sequence[RowT],
    make: Callable[[RowT], EntryView],
    *,
    body_from: int = 0,
    reserve: int = PAGE_RESERVE,
    newest: bool = False,
    shape: Callable[[EntryPageView], Any] = lambda view: view,
) -> tuple[list[EntryPageView], int]:
    """Записи страницы, что вошли в бюджет знаков, в порядке `rows`, и число всех `rows`.

    `newest` — бюджет набирается с конца `rows`, а не с начала: так страница «с конца дела»
    всегда несёт самую близкую к границе запись. Первая запись входит всегда, а если она
    одна не влезает, её тексты режутся по ступеням `SHRINK_STEPS`.
    """
    budget = RESPONSE_LIMIT - reserve
    bases = [make(row) for row in rows]
    views = [page_entry(base, body_from=body_from) for base in bases]
    if newest:
        views.reverse()
        bases.reverse()
    if views and _size(shape(views[0])) > budget:
        for step in SHRINK_STEPS:
            views[0] = page_entry(bases[0], body_from=body_from, step=step)
            if _size(shape(views[0])) <= budget:
                break
    used = 0
    count = 0
    for view in views:
        used += _size(shape(view))
        if used > budget and count > 0:
            break
        count += 1
    shown = views[:count]
    if newest:
        shown.reverse()
    return shown, len(views)


def entries_page[RowT](
    rows: Sequence[RowT],
    make: Callable[[RowT], EntryView],
    *,
    service_cursor: str | None,
    cursor_key: Callable[[EntryPageView], int],
    body_from: int = 0,
    reserve: int = PAGE_RESERVE,
    shape: Callable[[EntryPageView], Any] = lambda view: view,
) -> PageView[Any]:
    """Страница записей по бюджету знаков.

    `rows` — записи, которые отдал сервис по `limit`; `make` строит запись ответа;
    `cursor_key` — число, по которому курсор страницы ведёт дальше (`no` в деле, `seq` в
    ленте). Если вошли не все строки, курсор встаёт на последнюю вошедшую, иначе остаётся
    курсор сервиса. `shape` приводит запись к виду ответа инструмента; размер считается по нему.
    """
    shown, total = fit_entries(rows, make, body_from=body_from, reserve=reserve, shape=shape)
    if len(shown) < total:
        edge = shown[-1]
        next_cursor = encode_sort_cursor([cursor_key(edge)], uuid.UUID(edge.id))
    else:
        next_cursor = service_cursor
    return page([shape(view) for view in shown], next_cursor=next_cursor)
