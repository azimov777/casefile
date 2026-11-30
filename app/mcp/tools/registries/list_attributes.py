"""Инструмент `list_attributes`: нынешние значения атрибутов проекта или области страницами.

Число атрибутов не ограничено, значение — до 1 000 знаков, поэтому страница набирается по
бюджету знаков ответа (TRK-812, TRK/mcp#85), а не по числу строк: `limit` задаёт верх, а
сколько строк влезло, решает мера `fit_within`. Строка — имя и значение; кто и когда
менял, в строке не стоит (решение TRK-812#7): это история, её читает `read_project_entries`.
"""

from app.mcp.arguments import CaseOwnerKeyArg, CursorArg, LimitArg
from app.mcp.response_size import RESPONSE_LIMIT, compact_json, fit_within, length
from app.mcp.tools.registries.get_project import AttributeView
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import CountedPageView
from app.services import areas as areas_service
from app.services import attributes as attributes_service

#: Служебные поля страницы: `total` и `next_cursor` (до ≈ 100 знаков).
PAGE_RESERVE = 300


def register(tools: Toolset) -> None:
    """Объявляет `list_attributes`."""
    runtime = tools.runtime

    @tools.tool(title="List attributes", annotations=READ_ONLY)
    async def list_attributes(
        key: CaseOwnerKeyArg, limit: LimitArg = None, cursor: CursorArg = None
    ) -> CountedPageView[AttributeView]:
        """Lists the current attribute values of a project or an area by pages, ordered by
        name ignoring case: name and value of each. A page stops short of `limit` when
        the values fill it; 200 attributes is the most a page holds. The history of one attribute
        is `read_project_entries` with `attribute`.
        """
        async with runtime.call() as (session, actor):
            found = await areas_service.get_owner(session, key)
            listed = await attributes_service.list_attributes_page(
                session,
                found,
                actor=actor,
                limit=await tools.page_limit(session, limit),
                cursor=cursor,
            )
            rows = [AttributeView(name=item.name, value=item.value) for item in listed.items]
            count = fit_within(
                rows,
                lambda row: length(compact_json(row)) + 1,
                RESPONSE_LIMIT - PAGE_RESERVE,
            )
            shown = rows[:count]
            if count < len(rows):
                next_cursor = attributes_service.cursor_after(listed.items[count - 1])
            else:
                next_cursor = listed.next_cursor
            return CountedPageView(items=shown, next_cursor=next_cursor, total=listed.total or 0)
