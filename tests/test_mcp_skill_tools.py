"""Инструменты `list_skills` и `get_skill`: те же скилы каталога `skills/`, что отдаёт SEP-2640.

Каталог читается из папки, а не из списка в коде: новый скил попадает в оба инструмента и
в этот тест сам (TRK-817).
"""

import pytest
import yaml

from app.mcp.response_size import RESPONSE_LIMIT, compact_json, length
from app.mcp.skills import SKILLS_DIR
from app.mcp.tools.skills.get_skill import CHUNK_BUDGET, chunk
from conftest import Connect, call, tool_text

NAMES = sorted(item.parent.name for item in SKILLS_DIR.glob("*/SKILL.md"))


def front(name: str) -> dict[str, str]:
    text = (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
    return yaml.safe_load(text.split("---", 2)[1])  # type: ignore[no-any-return]


async def whole(session, name: str) -> str:  # type: ignore[no-untyped-def]
    """Текст скила, собранный из кусков по `next_offset`."""
    parts: list[str] = []
    offset = 0
    while True:
        answer = await call(session, "get_skill", name=name, offset=offset)
        assert length(compact_json(answer)) <= RESPONSE_LIMIT
        assert answer["offset"] == offset
        parts.append(answer["text"])
        if answer["next_offset"] is None:
            return "".join(parts)
        assert answer["next_offset"] == offset + len(answer["text"]) > offset
        offset = answer["next_offset"]


async def test_list_skills_names_every_folder(mcp_session: Connect, main_secret: str) -> None:
    async with mcp_session(main_secret) as session:
        answer = await call(session, "list_skills")
    assert [row["name"] for row in answer["skills"]] == NAMES
    for row in answer["skills"]:
        assert row["description"] == front(row["name"])["description"]
        assert row["uri"] == f"skill://{row['name']}/SKILL.md"


@pytest.mark.parametrize("name", NAMES)
async def test_get_skill_returns_the_file_and_the_resource(
    mcp_session: Connect, main_secret: str, name: str
) -> None:
    file_text = (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")
    async with mcp_session(main_secret) as session:
        text = await whole(session, name)
        first = await call(session, "get_skill", name=name)
        resource = await session.read_resource(f"skill://{name}/SKILL.md")
    assert text == file_text
    assert first["description"] == front(name)["description"]
    assert first["total_length"] == len(file_text)
    assert resource.contents[0].text == text  # type: ignore[union-attr]


async def test_an_unknown_skill_is_refused_with_the_catalog(
    mcp_session: Connect, main_secret: str
) -> None:
    async with mcp_session(main_secret) as session:
        result = await session.call_tool("get_skill", {"name": "no-such-skill"})
    assert result.is_error
    text = tool_text(result)
    assert "skill_not_found" in text
    for name in NAMES:
        assert name in text


async def test_an_offset_past_the_end_is_an_empty_last_piece(
    mcp_session: Connect, main_secret: str
) -> None:
    async with mcp_session(main_secret) as session:
        answer = await call(session, "get_skill", name=NAMES[0], offset=10_000_000)
    assert answer["text"] == ""
    assert answer["next_offset"] is None


def test_a_piece_fits_the_budget_whatever_the_escaping() -> None:
    """Перевод строки и кавычка в JSON занимают два знака: кусок режется по упакованной длине."""
    text = '"\n' * (CHUNK_BUDGET)
    piece = chunk(text, 0)
    assert 0 < len(piece) < len(text)
    assert length(compact_json(piece)) <= CHUNK_BUDGET
