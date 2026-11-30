"""Инструмент `create_project`: новый проект — или, по адресу `ПРОЕКТ/ключ`, новая
область проекта.

Своего инструмента у области нет (TRK#57): аргументы те же — ключ, название,
описание, — и отдельный инструмент стоил бы в `tools/list` больше, чем укладывается в
предел задачи (замер — дело TRK-555). Здесь же агент впервые встречает само понятие,
поэтому описание определяет его и называет границу с задачей-родителем.
"""

from typing import Annotated

from pydantic import Field

from app.db.models.area import Area
from app.db.models.project import Project
from app.domain import write_limits as limits
from app.domain.areas import MAX_AREA_KEY_LENGTH, is_area_address
from app.domain.projects import MAX_PROJECT_KEY_LENGTH
from app.mcp.arguments import IdempotencyKeyArg, text_field
from app.mcp.idempotency import Once
from app.mcp.tools.registries.views import ProjectKeyView, project_key
from app.mcp.toolset import FILING, Toolset
from app.services import areas as areas_service
from app.services import projects as projects_service

NewProjectKeyArg = Annotated[
    str,
    Field(
        description=(
            f"Key of the new project: up to {MAX_PROJECT_KEY_LENGTH} characters, a Latin "
            "letter followed by Latin letters or digits (`invalid_project_key` otherwise). "
            "It is stored upper-case, never changes and prefixes the key of every task of "
            "the project. A key already taken, in any case, is refused with "
            "`project_key_taken`.\n"
            "An address `PROJECT/key` creates an area of that project; its key is up to "
            f"{MAX_AREA_KEY_LENGTH} characters, lower-case Latin letters, digits and inner "
            "hyphens (`invalid_area_key` otherwise), and a key taken there is refused with "
            "`area_key_taken`"
        ),
        examples=["TRK"],
        json_schema_extra={"maxLength": MAX_PROJECT_KEY_LENGTH + 1 + MAX_AREA_KEY_LENGTH},
    ),
]

ProjectTitleArg = Annotated[str, text_field("Project title", limits.PROJECT_TITLE)]


ProjectDescriptionArg = Annotated[
    str,
    text_field(
        'Short "what this is", measured after trimming. It rides in the card of every '
        "task of the project",
        limits.PROJECT_DESCRIPTION,
    ),
]


def register(tools: Toolset) -> None:
    """Объявляет `create_project`."""
    runtime = tools.runtime

    @tools.tool(title="Create project", annotations=FILING, creating=True)
    async def create_project(
        key: NewProjectKeyArg,
        title: ProjectTitleArg,
        description: ProjectDescriptionArg = "",
        idempotency_key: IdempotencyKeyArg = None,
    ) -> ProjectKeyView:
        """Creates a project with a key, a title and a description.

        With an address it creates an area: an endless part of a project's work with
        its own attributes and case, and no status, assignee, checks or closing; work with
        a check that ends it is a parent task with children. The tools of a project take
        the area address in place of the project key.
        """
        async with runtime.call() as (session, actor):
            check = limits.WriteLimits()
            check.text("title", title, limits.PROJECT_TITLE)
            check.text("description", description, limits.PROJECT_DESCRIPTION)
            marks = check.finish(key=key)

            async def create() -> ProjectKeyView:
                created: Project | Area
                if is_area_address(key):
                    created = await areas_service.create_area(
                        session, actor=actor, address=key, title=title, description=description
                    )
                else:
                    created = await projects_service.create_project(
                        session, actor=actor, key=key, title=title, description=description
                    )
                return project_key(created, over_limit=marks)

            return await Once.of(create_project, session, actor, idempotency_key).run(
                result=ProjectKeyView,
                request={"key": key, "title": title, "description": description},
                build=create,
            )
