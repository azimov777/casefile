"""Инструмент `list_areas`: области проекта строкой — адрес, название, описание, числа знания."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.area import Area
from app.db.pagination import MIN_PAGE_SIZE, InvalidPageSizeError
from app.domain.areas import MAX_AREA_DESCRIPTION_LENGTH
from app.domain.tasks import MAX_TITLE_LENGTH
from app.mcp.arguments import CursorArg, LimitArg, ProjectKeyArg
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import CountedPageView
from app.services import areas as areas_service
from app.services import decisions as decisions_service
from app.services import projects as projects_service
from app.services.auth import Actor

IncludeArchivedAreasArg = Annotated[
    bool,
    Field(description="Also list archived areas; without it they are left out"),
]

#: Наибольшая страница (TRK-813): строка на пределах — адрес 49, название 255, описание 320,
#: два числа до шести цифр, время архива с долями секунды и оболочка — 753 знака компактного
#: JSON; служебные поля с курсором — около 180. B = R + N × (L + e) ≤ W = 35 000 даёт
#: N = 46 (TRK/mcp#85, раздел 4); предел на фикстуре держит `tests/test_mcp_response_size.py`.
MAX_AREAS_PAGE = 46  # то же число названо в описании инструмента


class AreaRowView(BaseModel):
    """Area in one line."""

    address: str
    title: str = Field(description=f"Title of the area, up to {MAX_TITLE_LENGTH} characters")
    description: str = Field(
        description=(
            f"What the area is, up to {MAX_AREA_DESCRIPTION_LENGTH} characters; may be empty"
        )
    )
    decisions: int = Field(description="Number of decisions in force in the area's case")
    findings: int = Field(description="Number of findings in force in the area's case")
    archived_at: datetime | None = Field(
        description="When the area was archived, `null` while it is active"
    )


def register(tools: Toolset) -> None:
    """Объявляет `list_areas`."""
    runtime = tools.runtime

    @tools.tool(title="List areas", annotations=READ_ONLY)
    async def list_areas(
        key: ProjectKeyArg,
        include_archived: IncludeArchivedAreasArg = False,
        limit: LimitArg = None,
        cursor: CursorArg = None,
    ) -> CountedPageView[AreaRowView]:
        """Lists the areas of one project by address, one page at a time: `address`, `title`,
        `description`, the number of `decisions` and `findings` in force and `archived_at`.
        `limit` above 46 gets `invalid_page_size`.

        `total` is the number of areas the call matches at the moment of reading. An area's
        decisions and findings in force are listed by `list_project_entries` with its address, their
        bodies by `read_project_entries`.
        """
        async with runtime.call() as (session, actor):
            size = await tools.page_limit(session, limit)
            if not MIN_PAGE_SIZE <= size <= MAX_AREAS_PAGE:
                if limit:
                    raise InvalidPageSizeError(
                        details={"limit": size, "min": MIN_PAGE_SIZE, "max": MAX_AREAS_PAGE}
                    )
                size = MAX_AREAS_PAGE
            project = await projects_service.get_project(session, key)
            listed = await areas_service.list_areas_by_key(
                session,
                project,
                actor=actor,
                include_archived=include_archived,
                limit=size,
                cursor=cursor,
            )
            rows = [await _row(session, area, actor=actor) for area in listed.items]
            return CountedPageView(
                items=rows, next_cursor=listed.next_cursor, total=listed.total or 0
            )


async def _row(session: AsyncSession, area: Area, *, actor: Actor) -> AreaRowView:
    """Строка области: действующие решения и находки числом."""
    knowledge = await decisions_service.case_knowledge(session, area, actor=actor)
    return AreaRowView(
        address=area.address,
        title=area.title,
        description=area.description,
        decisions=len(knowledge.decisions),
        findings=len(knowledge.findings),
        archived_at=area.archived_at,
    )
