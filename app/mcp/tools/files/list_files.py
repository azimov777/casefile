"""Инструмент `list_files`: файлы установки с поиском по имени, отбором и сортировкой."""

from typing import Annotated, Literal

from pydantic import Field

from app.db.pagination import MIN_PAGE_SIZE, InvalidPageSizeError
from app.domain.files import FileSort
from app.domain.write_limits import FILE_FILTER
from app.mcp.arguments import CursorArg, LimitArg
from app.mcp.tools.files.views import FileCardView, file_card
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import PageView, page
from app.services import files as files_service

ProjectFilterArg = Annotated[
    str | None,
    Field(
        description=(
            "Only this project's files; an archived project's only when named here. An "
            "unknown key is refused with `project_not_found`"
        )
    ),
]
QueryArg = Annotated[
    str | None,
    Field(
        description="Only names containing this text, any case; up to 255 characters",
        json_schema_extra={"maxLength": FILE_FILTER.soft},
    ),
]
TypeFilterArg = Annotated[
    str | None,
    Field(
        description=(
            "Only this media type, or a family: `image/png`, `image` or `image/*`; up to "
            "255 characters"
        ),
        json_schema_extra={"maxLength": FILE_FILTER.soft},
    ),
]
UnopenedArg = Annotated[
    bool,
    Field(description="Only images not opened for the installation's term of days (`unopened`)"),
]
SortArg = Annotated[
    Literal["added", "opened", "size", "type"],
    Field(
        description=(
            "Order by the time added, the time last opened (never opened: the time added), "
            "size or media type"
        )
    ),
]


#: Наибольшая страница (TRK-810): карточка на пределах — имя и тип по 255, подпись 64, ключ
#: проекта 16, метки времени и числа; граница B = R + N × (L + e) ≤ W = 35 000 (TRK/mcp#85,
#: раздел 4). Замер строки и N держит `tests/test_list_files_length.py`.
MAX_FILES_PAGE = 31


def register(tools: Toolset) -> None:
    """Объявляет `list_files`."""
    runtime = tools.runtime

    @tools.tool(title="List files", annotations=READ_ONLY)
    async def list_files(
        project: ProjectFilterArg = None,
        query: QueryArg = None,
        mime_type: TypeFilterArg = None,
        sort: SortArg = "added",
        descending: bool = True,
        include_deleted: bool = False,
        unopened: UnopenedArg = False,
        limit: LimitArg = None,
        cursor: CursorArg = None,
    ) -> PageView[FileCardView]:
        """Lists the installation's files as cards, without bytes. Tombstones of deleted
        files are left out unless `include_deleted` is set. Listing does not mark a file
        as opened. An image not opened for the installation's term of days carries `unopened`
        and is picked by the `unopened` argument; a person or an agent may delete it, the
        tracker never does. `limit` is at most 31 here; the rest comes by `next_cursor`.
        """
        async with runtime.call() as (session, actor):
            size = await tools.page_limit(session, limit)
            if not MIN_PAGE_SIZE <= size <= MAX_FILES_PAGE:
                if limit:
                    raise InvalidPageSizeError(
                        details={"limit": size, "min": MIN_PAGE_SIZE, "max": MAX_FILES_PAGE}
                    )
                size = MAX_FILES_PAGE
            listed = await files_service.list_files(
                session,
                actor=actor,
                project=project,
                query=query,
                mime_type=mime_type,
                sort=FileSort(sort),
                descending=descending,
                include_deleted=include_deleted,
                unopened=unopened,
                limit=size,
                cursor=cursor,
            )
            return page((file_card(item) for item in listed.items), next_cursor=listed.next_cursor)
