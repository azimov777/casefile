"""Инструмент `list_skills`: скилы каталога строкой — имя, описание и адрес."""

from pydantic import BaseModel, Field

from app.mcp.skills import skill_catalog
from app.mcp.toolset import READ_ONLY, Toolset


class SkillRowView(BaseModel):
    """Skill in one line: name, what it is for and its resource address."""

    name: str = Field(description="Skill name, the `name` argument of `get_skill`")
    description: str = Field(description="What the skill is for and when it applies")
    uri: str = Field(description="Address of the skill's `SKILL.md`, read by `resources/read`")


class SkillListView(BaseModel):
    """All skills of the catalog."""

    skills: list[SkillRowView]


def register(tools: Toolset) -> None:
    """Объявляет `list_skills`."""

    @tools.tool(title="List skills", annotations=READ_ONLY)
    async def list_skills() -> SkillListView:
        """Lists the skills the server carries: name, description and resource address
        of each, ordered by name. The catalog is small and fixed by the installed release,
        so there are no pages. A skill's text is returned by `get_skill`.
        """
        return SkillListView(
            skills=[
                SkillRowView(name=skill.name, description=skill.description, uri=skill.uri)
                for skill in skill_catalog().values()
            ]
        )
