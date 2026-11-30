"""`list_areas` и `list_see_also` (TRK-813): обход страницами даёт те же строки, что `get_project`.

Вызовы идут настоящим клиентом SDK, как в `tests/test_mcp_area_links.py`. Предел ответа на
крупных данных держит `tests/test_mcp_response_size.py`; здесь — совпадение со чтением
`get_project`, курсор, архивные и отказы.
"""

import json
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Project
from app.domain.areas import MAX_AREA_DESCRIPTION_LENGTH
from app.mcp.response_size import RESPONSE_LIMIT
from app.mcp.tools.links.list_see_also import MAX_SEE_ALSO_PAGE
from app.mcp.tools.registries.list_areas import MAX_AREAS_PAGE
from app.services import areas as areas_service
from app.services.auth import Actor
from conftest import Connect, call, refuse

AREAS = 35
SOURCE = "TRK/area-00"


@pytest.fixture
async def areas(db_session: AsyncSession, main_actor: Actor, project: Project) -> None:
    """Тридцать пять областей с описаниями на пределе, последняя в архиве."""
    del project
    for number in range(AREAS):
        await areas_service.create_area(
            db_session,
            actor=main_actor,
            address=f"TRK/area-{number:02d}",
            title=f"Область {number}",
            description=("д" * MAX_AREA_DESCRIPTION_LENGTH),
        )
    last = await areas_service.get_area(db_session, f"TRK/area-{AREAS - 1:02d}")
    await areas_service.archive_area(db_session, last, actor=main_actor, reason="Архив")
    await db_session.commit()


async def walk(session: Any, tool: str, **arguments: Any) -> tuple[list[dict[str, Any]], int]:
    """Все строки инструмента по `next_cursor` и `total` первой страницы."""
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    total = -1
    while True:
        answer = await call(session, tool, **arguments, cursor=cursor)
        assert RESPONSE_LIMIT >= response_length_of(answer)
        total = answer["total"] if total < 0 else total
        assert answer["total"] == total
        rows += answer["items"]
        cursor = answer["next_cursor"]
        if cursor is None:
            return rows, total


def response_length_of(answer: dict[str, Any]) -> int:
    return len(json.dumps(answer, ensure_ascii=False, separators=(",", ":")).encode("utf-16-le")) // 2


async def test_list_areas_walk_equals_get_project(
    mcp_session: Connect, task_secret: str, areas: None
) -> None:
    del areas
    async with mcp_session(task_secret) as session:
        for archived in (False, True):
            rows, total = await walk(
                session, "list_areas", key="TRK", include_archived=archived, limit=7
            )
            project = await call(
                session, "get_project", key="TRK", include_archived_areas=archived
            )
            expected = [item["address"] for item in project["areas"]]
            assert [row["address"] for row in rows] == sorted(expected)
            assert total == len(expected) == len(rows)
            assert all(
                row["description"] == "д" * MAX_AREA_DESCRIPTION_LENGTH
                for row in rows
                if row["address"].startswith("TRK/area-")
            )
            assert {row["address"]: row["archived_at"] for row in rows} == {
                item["address"]: item["archived_at"] for item in project["areas"]
            }
        whole = await call(session, "list_areas", key="TRK", include_archived=True)
    assert whole["items"]
    assert {"address", "title", "description", "decisions", "findings", "archived_at"} == set(
        whole["items"][0]
    )


async def test_list_areas_counts_decisions_and_refuses(
    mcp_session: Connect, task_secret: str, areas: None
) -> None:
    del areas
    async with mcp_session(task_secret) as session:
        await call(
            session,
            "add_project_entry",
            key=SOURCE,
            type="decision",
            title="Решение",
            body="Текст",
        )
        await call(
            session, "add_project_entry", key=SOURCE, type="finding", title="Находка", body="Т"
        )
        listed = await call(session, "list_areas", key="TRK")
        too_big = await refuse(session, "list_areas", key="TRK", limit=MAX_AREAS_PAGE + 1)
        broken = await refuse(session, "list_areas", key="TRK", cursor="не курсор")
        unknown = await refuse(session, "list_areas", key="NOPE")
    first = listed["items"][0]
    assert (first["address"], first["decisions"], first["findings"]) == (SOURCE, 1, 1)
    assert "invalid_page_size" in too_big
    assert "invalid_cursor" in broken
    assert "project_not_found" in unknown


async def test_list_see_also_walk_equals_get_project(
    mcp_session: Connect, task_secret: str, areas: None
) -> None:
    del areas
    async with mcp_session(task_secret) as session:
        for number in range(1, 20):
            await call(
                session,
                "link",
                key=SOURCE,
                kind="see_also",
                other=f"TRK/area-{number:02d}",
                reason=f"Причина {number}",
            )
        rows, total = await walk(session, "list_see_also", key=SOURCE, limit=4)
        source = await call(session, "get_project", key=SOURCE)
        empty = await call(session, "list_see_also", key="TRK/area-01")
        project_key = await refuse(session, "list_see_also", key="TRK")
        too_big = await refuse(session, "list_see_also", key=SOURCE, limit=MAX_SEE_ALSO_PAGE + 1)
    assert total == len(rows) == 19
    assert rows == [
        {"address": item["address"], "title": item["title"], "reason": item["reason"]}
        for item in source["see_also"]
    ]
    assert empty == {"items": [], "next_cursor": None, "total": 0}
    assert "area_not_found" in project_key or "invalid_area_key" in project_key
    assert "invalid_page_size" in too_big
