"""Инструмент `update_project`: название и описание проекта или области."""

from typing import Annotated

from app.db.models.area import Area
from app.domain import write_limits as limits
from app.mcp.arguments import CaseOwnerKeyArg, text_field
from app.mcp.tools.registries.views import ProjectKeyView, project_key
from app.mcp.toolset import IDEMPOTENT_TASK_UPDATE, Toolset
from app.services import areas as areas_service
from app.services import projects as projects_service

# Отдельные аннотации для правки: `None` здесь означает «не передано». Осмысленного
# `null` ни у названия, ни у описания нет, поэтому третьего состояния и не нужно — в
# отличие от исполнителя задачи, который `null` как раз снимается.
ProjectTitleChangeArg = Annotated[
    str | None,
    text_field("New title; when left out, the title stays", limits.PROJECT_TITLE),
]

ProjectDescriptionChangeArg = Annotated[
    str | None,
    text_field(
        "New description, measured after trimming; when left out, the description stays",
        limits.PROJECT_DESCRIPTION,
    ),
]


def register(tools: Toolset) -> None:
    """Объявляет `update_project`."""
    runtime = tools.runtime

    @tools.tool(title="Update project", annotations=IDEMPOTENT_TASK_UPDATE)
    async def update_project(
        key: CaseOwnerKeyArg,
        title: ProjectTitleChangeArg = None,
        description: ProjectDescriptionChangeArg = None,
    ) -> ProjectKeyView:
        """Changes the title and description of a project or area card; a field left
        out stays. The key never changes. Each changed field files a `field_changed`
        entry with the previous and the new value in the card owner's case;
        a value equal to the current one files nothing.
        """
        async with runtime.call() as (session, actor):
            owner = await areas_service.get_owner(session, key)
            check = limits.WriteLimits()
            check.text("title", title, limits.PROJECT_TITLE)
            check.text("description", description, limits.PROJECT_DESCRIPTION)
            marks = check.finish(key=key)
            if isinstance(owner, Area):
                updated = await areas_service.update_area(
                    session, owner, actor=actor, title=title, description=description
                )
            else:
                updated = await projects_service.update_project(
                    session, owner, actor=actor, title=title, description=description
                )
            return project_key(updated, over_limit=marks)
