"""Инструмент `get_skill`: текст `SKILL.md` по имени, кусками, если не влезает в предел ответа.

Граница длины известна до вызова (TRK/mcp#85): кусок — не больше `CHUNK_BUDGET` знаков
после упаковки в JSON, остальное дочитывается по `next_offset`. Длина самого скила от
предела не зависит, поэтому и страницы не по числу элементов, а по знакам текста.
"""

from typing import Annotated

from pydantic import BaseModel, Field

from app.domain.errors import SkillNotFoundError
from app.mcp.errors import tool_error
from app.mcp.response_size import RESPONSE_LIMIT, compact_json, length
from app.mcp.skills import skill_catalog
from app.mcp.toolset import READ_ONLY, Toolset

#: Запас под поля ответа вокруг текста (имя, описание, адрес, числа).
_ENVELOPE = 2_000

#: Наибольшая длина куска в упакованном виде: текст идёт строкой JSON, где перевод строки и
#: кавычка занимают два знака.
CHUNK_BUDGET = RESPONSE_LIMIT - _ENVELOPE

NameArg = Annotated[
    str,
    Field(
        description=(
            "Skill name as `list_skills` returns it. An unknown name is refused with "
            "`skill_not_found`, whose details name every skill"
        ),
        examples=["casefile"],
    ),
]

OffsetArg = Annotated[
    int,
    Field(
        ge=0,
        description=(
            "Character of the skill text to start from; `0` reads from the start, then "
            "`next_offset` of the previous answer"
        ),
    ),
]


class SkillView(BaseModel):
    """One piece of a skill's text with its place in the whole."""

    name: str = Field(description="Skill name")
    description: str = Field(description="What the skill is for and when it applies")
    uri: str = Field(description="Address of the skill's `SKILL.md`, read by `resources/read`")
    text: str = Field(
        description=(
            "Piece of `SKILL.md` starting at `offset`, the file as it is, front matter included"
        )
    )
    offset: int = Field(description="Character of the whole text this piece starts at")
    total_length: int = Field(description="Length of the whole text in characters")
    next_offset: int | None = Field(
        description="`offset` of the next piece; `null` means this piece ends the text"
    )


def chunk(text: str, offset: int) -> str:
    """Кусок текста с `offset`, не длиннее `CHUNK_BUDGET` знаков в упакованном виде."""
    end = min(len(text), offset + CHUNK_BUDGET)
    while end > offset and length(compact_json(text[offset:end])) > CHUNK_BUDGET:
        end -= max((end - offset) // 20, 1)
    return text[offset:end]


def register(tools: Toolset) -> None:
    """Объявляет `get_skill`."""

    @tools.tool(title="Get skill", annotations=READ_ONLY)
    async def get_skill(name: NameArg, offset: OffsetArg = 0) -> SkillView:
        """Returns the text of one skill's `SKILL.md` by name, the same file the `skill://`
        resources serve. A text longer than one answer comes in pieces: `next_offset` is the
        `offset` of the next piece and `null` after the last. An unknown name is refused
        with `skill_not_found`.
        """
        skill = next((item for item in skill_catalog().values() if item.name == name), None)
        if skill is None:
            raise tool_error(
                SkillNotFoundError(
                    details={"skills": [item.name for item in skill_catalog().values()]}
                )
            )
        text = skill.text
        piece = chunk(text, offset)
        end = offset + len(piece)
        return SkillView(
            name=skill.name,
            description=skill.description,
            uri=skill.uri,
            text=piece,
            offset=offset,
            total_length=len(text),
            next_offset=end if end < len(text) else None,
        )
