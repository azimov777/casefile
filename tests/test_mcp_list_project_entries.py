"""`list_project_entries`: опись дела проекта и области страницами без тел (TRK-811).

Проверяется то, ради чего инструмент заведён: обход по курсору даёт ровно те записи, что
сегодня лежат в массивах чтения проекта (`case_knowledge`, `project_case_index`), страница
укладывается в предел, число всех честное, а статус решения и находки считается так же, как
у чтения дела.
"""

import json
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.area import Area
from app.db.models.project import Project
from app.domain.case import HEADING_PAGE_LIMIT, EntryType
from app.services import areas as areas_service
from app.services import case as case_service
from app.services import decisions as decisions_service
from app.services.auth import Actor
from conftest import Connect, call, refuse

WINDOW = 35_000
DECISIONS = 310
FINDINGS = 40
NOTES = 20


def compact_length(value: dict[str, Any]) -> int:
    """Длина компактного JSON `structuredContent`: способ счёта TRK-857#15."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


async def fill(db_session: AsyncSession, owner: Project | Area, actor: Actor) -> None:
    """Дело знания: сотни решений, каждое третье заменено, находки, заметки и записи
    других типов; названия на предельной длине."""
    previous: list[int] = []
    for index in range(DECISIONS):
        entry = await case_service.append_project_entry(
            db_session,
            owner,
            actor=actor,
            type=EntryType.DECISION,
            title=f"Решение {index} " + "д" * 240,
            body="Почему так",
            supersedes=[previous[-1]] if previous and index % 3 == 0 else None,
        )
        previous.append(entry.no)
    for index in range(FINDINGS):
        await case_service.append_project_entry(
            db_session,
            owner,
            actor=actor,
            type=EntryType.FINDING,
            title=f"Находка {index}",
            body="Что нашли",
            supersedes=None,
        )
    for index in range(NOTES):
        await case_service.append_project_entry(
            db_session,
            owner,
            actor=actor,
            type=EntryType.NOTE,
            title=f"Заметка {index}",
            body="Текст",
        )
    await db_session.flush()


async def walk(session: Any, **arguments: Any) -> list[dict[str, Any]]:
    """Все страницы обхода по `next_cursor`."""
    pages: list[dict[str, Any]] = []
    cursor = None
    while True:
        extra = {} if cursor is None else {"cursor": cursor}
        page = await call(
            session, "list_project_entries", limit=HEADING_PAGE_LIMIT, **arguments, **extra
        )
        pages.append(page)
        cursor = page["next_cursor"]
        if cursor is None:
            return pages


def refs_of(pages: list[dict[str, Any]]) -> list[str]:
    return [item["ref"] for page in pages for item in page["items"]]


@pytest.mark.parametrize("on_area", [False, True], ids=["project", "area"])
async def test_the_walk_equals_the_arrays_of_the_project_read(
    db_session: AsyncSession,
    mcp_session: Connect,
    task_secret: str,
    project: Project,
    main_actor: Actor,
    on_area: bool,
) -> None:
    """Обход действующих решений и находок даёт ровно `case_knowledge`; отбор без этих типов —
    номера `project_case_index`; страницы короче предела, тел и фактов в строках нет."""
    owner: Project | Area = project
    if on_area:
        owner = await areas_service.create_area(
            db_session, actor=main_actor, address="TRK/listing", title="Опись"
        )
    await fill(db_session, owner, main_actor)
    name = decisions_service.owner_name(owner)
    knowledge = await decisions_service.case_knowledge(db_session, owner, actor=main_actor)
    index = await case_service.project_case_index(db_session, owner, actor=main_actor)

    async with mcp_session(task_secret) as session:
        decisions = await walk(session, key=name, types=["decision"], in_force=True)
        findings = await walk(session, key=name, types=["finding"], in_force=True)
        rest = await walk(
            session,
            key=name,
            types=[t.value for t in EntryType if t not in (EntryType.DECISION, EntryType.FINDING)],
        )
        everything = await walk(session, key=name)
        out_of_force = await walk(session, key=name, in_force=False)
        found = await call(session, "list_project_entries", key=name, text="Находка 7")
        refused = await refuse(
            session, "list_project_entries", key=name, limit=HEADING_PAGE_LIMIT + 1
        )

    assert refs_of(decisions) == [item.ref for item in knowledge.decisions]
    assert refs_of(findings) == [item.ref for item in knowledge.findings]
    assert len(refs_of(decisions)) > HEADING_PAGE_LIMIT
    assert [item["no"] for page in rest for item in page["items"]] == [row.no for row in index]
    assert decisions[0]["total"] == len(knowledge.decisions)
    assert everything[0]["total"] == len(refs_of(everything))
    assert all(compact_length(page) <= WINDOW for page in (*decisions, *everything))
    assert all(
        "body" not in item and "facts" not in item for page in decisions for item in page["items"]
    )
    assert {item["status"] for page in decisions for item in page["items"]} == {"in_force"}
    assert {item["status"] for page in out_of_force for item in page["items"]} == {"superseded"}
    assert all(
        isinstance(item["superseded_by"], int) for page in out_of_force for item in page["items"]
    )
    assert [item["title"] for item in found["items"]] == ["Находка 7"]
    assert "invalid_page_size" in refused
