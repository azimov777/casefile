"""Инструмент `get_project`: карточка проекта или области и числа — списков в ответе нет.

По слову владельца (TRK-806#7) каждый список, который раньше ехал в этом ответе, читается
своим инструментом страницами: атрибуты — `list_attributes`, решения и находки в силе и
опись дела — `list_project_entries`, области — `list_areas`, связи области — `list_see_also`.
Здесь о каждом списке только число и имя инструмента, который его читает; ответ короткий
на любых данных (предел 35 000 знаков, TRK-805).

Отдельного чтения области нет намеренно (TRK#57; замер — дело TRK-555): область устроена
как проект и отвечает той же формой, числа областей и связей у неё свои.
"""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field

from app.db.models.area import Area
from app.domain.projects import MAX_PROJECT_DESCRIPTION_LENGTH
from app.mcp.arguments import CaseOwnerKeyArg
from app.mcp.toolset import READ_ONLY, Toolset
from app.services import area_links as area_links_service
from app.services import areas as areas_service
from app.services import attributes as attributes_service
from app.services import case as case_service
from app.services import decisions as decisions_service
from app.services.case import CaseOwner, owner_name
from app.services.decisions import CaseKnowledge

IncludeArchivedAreasArg = Annotated[
    bool,
    Field(description="Also list archived areas"),
]


class AttributeView(BaseModel):
    """Current value of a project attribute."""

    name: str = Field(description="Name as it was first set; matching ignores case")
    value: str


class ProjectView(BaseModel):
    """Project or area: the card and the numbers of its lists."""

    key: str = Field(description="Project key, or the address `PROJECT/key` of an area")
    title: str
    description: str = Field(
        description=(
            f'Short "what this is" of the project, up to {MAX_PROJECT_DESCRIPTION_LENGTH} '
            "characters; may be empty. Every task card carries it too"
        )
    )
    archived_at: datetime | None = Field(
        description=(
            "When the project was archived, `null` while it is active. An archived project "
            "and its tasks refuse changes with `project_archived`, an archived area "
            "with `area_archived`; `restore_project` lifts it"
        )
    )
    attribute_count: int = Field(
        description="Number of attributes; `list_attributes` lists their current values"
    )
    decision_count: int = Field(
        description=(
            "Number of decisions in force. They set the work: `list_project_entries` with "
            "`types=[\"decision\"]` and `in_force=true` lists them"
        )
    )
    finding_count: int = Field(
        description=(
            "Number of findings in force; `list_project_entries` with `types=[\"finding\"]` "
            "and `in_force=true` lists them"
        )
    )
    area_count: int = Field(
        description=(
            "Number of areas, archived ones only with `include_archived_areas`; `list_areas` "
            "lists them. 0 for an area"
        )
    )
    see_also_count: int = Field(
        description=(
            "Number of areas whoever works in this area also reads; `list_see_also` lists "
            "them. 0 for a project"
        )
    )
    entry_count: int = Field(
        description=(
            "Number of entries in the case, decisions and findings out of force among them; "
            "`list_project_entries` without filters lists their titles"
        )
    )


def project(
    item: CaseOwner,
    *,
    attributes: int,
    knowledge: CaseKnowledge,
    areas: int,
    see_also: int,
    index: int,
) -> ProjectView:
    """Проект (или область) с описанием — общим контекстом всех его задач — и числами его
    списков.

    Короче ответа REST: `id`, счётчик номеров и времена правки интерфейсу нужны, а агенту
    нет, и каждое лишнее поле здесь оплачено его контекстом. Знание — у проекта и у
    области одной формой (решение TRK#57, раздел 6). Все записи дела — опись без решений и
    находок и все решения и находки с невступившими в силу вместе (`knowledge.totals`).
    """
    return ProjectView(
        key=owner_name(item),
        title=item.title,
        description=item.description,
        archived_at=item.archived_at,
        attribute_count=attributes,
        decision_count=len(knowledge.decisions),
        finding_count=len(knowledge.findings),
        area_count=areas,
        see_also_count=see_also,
        entry_count=index + sum(knowledge.totals.values()),
    )


def register(tools: Toolset) -> None:
    """Объявляет `get_project`."""
    runtime = tools.runtime

    @tools.tool(title="Get project", annotations=READ_ONLY)
    async def get_project(
        key: CaseOwnerKeyArg, include_archived_areas: IncludeArchivedAreasArg = False
    ) -> ProjectView:
        """Returns one project by its key, or an area by its address in the same shape: the
        card (key, title, description, `archived_at`) and the number of each of its lists,
        no list itself. Each number names the tool that lists it.

        To enter a project or an area, read its decisions and findings in force with one
        call, `list_project_entries(key=..., types=["decision", "finding"], in_force=true)`,
        then the bodies with `read_project_entries`. A decision a human rejected or
        removed is not in force.

        The keys of the installation's projects are listed by `list_projects`.
        """
        async with runtime.call() as (session, actor):
            found = await areas_service.get_owner(session, key)
            attributes = await attributes_service.list_attributes(session, found, actor=actor)
            knowledge = await decisions_service.case_knowledge(session, found, actor=actor)
            areas = (
                []
                if isinstance(found, Area)
                else await areas_service.list_areas(
                    session, found, actor=actor, include_archived=include_archived_areas
                )
            )
            see_also = (
                await area_links_service.list_see_also(session, found)
                if isinstance(found, Area)
                else []
            )
            index = await case_service.project_case_index(session, found, actor=actor)
            return project(
                found,
                attributes=len(attributes),
                knowledge=knowledge,
                areas=len(areas),
                see_also=len(see_also),
                index=len(index),
            )
