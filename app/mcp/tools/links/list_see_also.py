"""Инструмент `list_see_also`: связи области с другими областями — адрес, название, причина."""

from typing import Annotated

from pydantic import BaseModel, Field

from app.db.pagination import MIN_PAGE_SIZE, InvalidPageSizeError
from app.domain.area_links import MAX_AREA_LINK_REASON_LENGTH
from app.domain.tasks import MAX_TITLE_LENGTH
from app.mcp.arguments import CursorArg, LimitArg
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import CountedPageView
from app.services import area_links as area_links_service
from app.services import areas as areas_service

AreaAddressArg = Annotated[
    str,
    Field(
        description="Area address `PROJECT/key`, case-insensitive",
    ),
]

#: Наибольшая страница (TRK-813): строка на пределах — адрес 49, название 255, причина 200 и
#: оболочка — 541 знак компактного JSON; служебные поля с курсором — около 180.
#: B = R + N × (L + e) ≤ W = 35 000 даёт N = 64 (TRK/mcp#85, раздел 4); предел на фикстуре
#: держит `tests/test_mcp_response_size.py`.
MAX_SEE_ALSO_PAGE = 64  # то же число названо в описании инструмента


class SeeAlsoLineView(BaseModel):
    """Area that whoever works in the asked area also reads, with the reason."""

    address: str
    title: str = Field(description=f"Title of the area, up to {MAX_TITLE_LENGTH} characters")
    reason: str = Field(
        description=f"Why the area is read together, up to {MAX_AREA_LINK_REASON_LENGTH} characters"
    )


def register(tools: Toolset) -> None:
    """Объявляет `list_see_also`."""
    runtime = tools.runtime

    @tools.tool(title="List area links", annotations=READ_ONLY)
    async def list_see_also(
        key: AreaAddressArg, limit: LimitArg = None, cursor: CursorArg = None
    ) -> CountedPageView[SeeAlsoLineView]:
        """Lists the areas that whoever works in one area also reads, one page at a time by
        address: `address`, `title` of the linked area and the `reason`. `limit` above 64 gets
        `invalid_page_size`.

        Only the links set from this area are listed, not the links to it; the linked area's
        own links are not followed. `total` is the number of links at the moment of reading.
        A project key is refused.
        """
        async with runtime.call() as (session, _):
            size = await tools.page_limit(session, limit)
            if not MIN_PAGE_SIZE <= size <= MAX_SEE_ALSO_PAGE:
                if limit:
                    raise InvalidPageSizeError(
                        details={"limit": size, "min": MIN_PAGE_SIZE, "max": MAX_SEE_ALSO_PAGE}
                    )
                size = MAX_SEE_ALSO_PAGE
            area = await areas_service.get_area(session, key)
            listed = await area_links_service.list_see_also_page(
                session, area, limit=size, cursor=cursor
            )
            lines = [
                SeeAlsoLineView(
                    address=link.target.address, title=link.target.title, reason=link.reason
                )
                for link in listed.items
            ]
            return CountedPageView(
                items=lines, next_cursor=listed.next_cursor, total=listed.total or 0
            )
