"""`get_project` (TRK-814): карточка и числа, списков нет; вход по тексту скила собирает решения.

Проект с 300 решениями в силе и областью с 60 вызывается настоящим клиентом SDK. Первая проверка:
в ответе нет ни одного поля-списка, а каждое число равно числу строк обхода своего
инструмента (`list_attributes`, `list_areas`, `list_see_also`, `list_project_entries`).
Вторая: вход, как его описывает скил `casefile` (`get_project`, затем `list_project_entries`
с `types=["decision"]` и `in_force=true` по курсору), даёт ровно множество действующих
решений сервиса — проекта и области.
"""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Project
from app.services import areas as areas_service
from app.services import decisions as decisions_service
from app.services.auth import Actor
from conftest import Connect, call

PROJECT_DECISIONS = 301
AREA_DECISIONS = 60
AREA = "TRK/ground"
SEE_ALSO_TARGET = "TRK/side"


@pytest.fixture
async def world(
    db_session: AsyncSession,
    main_actor: Actor,
    mcp_session: Connect,
    task_secret: str,
    project: Project,
) -> None:
    del project
    for address in (AREA, SEE_ALSO_TARGET):
        await areas_service.create_area(
            db_session, actor=main_actor, address=address, title=address, description="d"
        )
    await db_session.commit()
    async with mcp_session(task_secret) as session:
        for owner, count in (("TRK", PROJECT_DECISIONS), (AREA, AREA_DECISIONS)):
            first = 0
            for number in range(count):
                added = await call(
                    session,
                    "add_project_entry",
                    key=owner,
                    type="decision",
                    title=f"Решение {number}",
                    **({"supersedes": [first]} if number == 1 and first else {}),
                )
                first = first or int(added["no"])
            # Одно решение заменено, одна находка и одна заметка — в число не входят.
            await call(session, "add_project_entry", key=owner, type="finding", title="Находка")
            await call(session, "add_project_entry", key=owner, type="note", title="Заметка")
        await call(session, "set_attribute", key=AREA, name="one", value="1")
        await call(session, "set_attribute", key="TRK", name="two", value="2")
        await call(session, "link", key=AREA, kind="see_also", other=SEE_ALSO_TARGET, reason="r")


async def walk(session: Any, tool: str, **arguments: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        answer = await call(session, tool, **arguments, cursor=cursor)
        rows += answer["items"]
        cursor = answer["next_cursor"]
        if cursor is None:
            return rows


async def test_get_project_has_no_lists_and_every_number_equals_its_walk(
    mcp_session: Connect, task_secret: str, world: None
) -> None:
    del world
    async with mcp_session(task_secret) as session:
        for key in ("TRK", AREA):
            card = await call(session, "get_project", key=key)
            assert not [name for name, value in card.items() if isinstance(value, list | dict)]
            assert set(card) == {
                "key",
                "title",
                "description",
                "archived_at",
                "attribute_count",
                "decision_count",
                "finding_count",
                "area_count",
                "see_also_count",
                "entry_count",
            }
            decisions = await walk(
                session, "list_project_entries", key=key, types=["decision"], in_force=True
            )
            findings = await walk(
                session, "list_project_entries", key=key, types=["finding"], in_force=True
            )
            everything = await walk(session, "list_project_entries", key=key)
            attributes = await walk(session, "list_attributes", key=key)
            assert card["decision_count"] == len(decisions)
            assert len(decisions) == (PROJECT_DECISIONS if key == "TRK" else AREA_DECISIONS) - 1
            assert card["finding_count"] == len(findings) == 1
            assert card["entry_count"] == len(everything)
            assert card["attribute_count"] == len(attributes) == 1
            if key == "TRK":
                assert card["area_count"] == len(await walk(session, "list_areas", key=key)) == 3
                assert card["see_also_count"] == 0
            else:
                assert card["area_count"] == 0
                links = await walk(session, "list_see_also", key=key)
                assert card["see_also_count"] == len(links) == 1


async def test_entry_by_the_skill_text_collects_exactly_the_decisions_in_force(
    mcp_session: Connect, task_secret: str, db_session: AsyncSession, main_actor: Actor, world: None
) -> None:
    del world
    async with mcp_session(task_secret) as session:
        for key in ("TRK", AREA):
            card = await call(session, "get_project", key=key)
            walked = await walk(
                session, "list_project_entries", key=key, types=["decision"], in_force=True
            )
            owner = await areas_service.get_owner(db_session, key)
            knowledge = await decisions_service.case_knowledge(db_session, owner, actor=main_actor)
            assert [row["ref"] for row in walked] == [d.ref for d in knowledge.decisions]
            assert card["decision_count"] == len(walked)
    assert len(walked) == AREA_DECISIONS - 1
