"""`get_project_case`, `get_area_case`, `get_discussion_case`: дело подряд страницами
(TRK-876, TRK-877, решение TRK~48#5).

Данные идут сервисами, мимо проверки пределов MCP: прежние записи в базе бывают до 65 536
знаков. Проверяется то, что обещают описания инструментов: каждая запись ровно один раз,
порядок записей на странице по возрастанию номера, у всех четырёх с начала, `page: "last"`,
`order` и отбор `at` в `query`, тело знак в знак, страница не длиннее предела ответа.
"""

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.entry import Entry
from app.db.models.project import Project
from app.domain.case import EntryType
from app.domain.write_limits import ENTRY_BODY
from app.mcp.response_size import RESPONSE_LIMIT
from app.services import areas as areas_service
from app.services import case as case_service
from app.services import discussions as discussions_service
from app.services.auth import Actor
from conftest import Connect, call
from test_mcp_entry_pages import ENTRIES, answer_length, body_of

SHORT = 12  # короткие записи в конце дела: страница `page: "last"` с `limit` 10 целиком в бюджете

TOOLS = ("get_project_case", "get_area_case", "get_discussion_case")


async def filled(db_session: AsyncSession, actor: Actor, project: Project, tool: str) -> str:
    """Дело владельца инструмента: записи разной длины и несколько коротких в конце."""
    area = await areas_service.create_area(
        db_session, actor=actor, address=f"{project.key}/cases", title="Дела"
    )
    discussion = await discussions_service.create_discussion(
        db_session,
        actor=actor,
        project=project,
        title="Обсуждение",
        opening=EntryType.NOTE,
        body="Начало",
    )
    owner, address = {
        "get_project_case": (project, project.key),
        "get_area_case": (area, area.address),
        "get_discussion_case": (discussion, discussion.address),
    }[tool]
    append = (
        case_service.add_discussion_entry
        if tool == "get_discussion_case"
        else case_service.append_project_entry
    )
    for number in range(ENTRIES + SHORT):
        await append(
            db_session,
            owner,
            actor=actor,
            type=EntryType.NOTE,
            title=f"Запись {number}",
            body=body_of(number) if number < ENTRIES else f"Короткая {number}",
        )
    await db_session.commit()
    return address


async def walk(session: Any, tool: str, key: str, **first: Any) -> list[dict[str, Any]]:
    """Все страницы: каждая в пределе ответа, непустая, с одной и той же шапкой."""
    pages: list[dict[str, Any]] = []
    arguments: dict[str, Any] = dict(first)
    while True:
        result = await call(session, tool, key=key, **arguments)
        assert answer_length(result) <= RESPONSE_LIMIT, answer_length(result)
        assert result["items"], "страница без записей"
        pages.append(result)
        if result["next_cursor"] is None:
            return pages
        arguments = {**first, "cursor": result["next_cursor"]}


def numbers_of(pages: list[dict[str, Any]]) -> list[int]:
    return [item["no"] for page in pages for item in page["items"]]


@pytest.mark.parametrize("tool", TOOLS)
async def test_every_entry_comes_once_from_the_start(
    tool: str,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key = await filled(db_session, main_actor, project, tool)
    async with mcp_session(main_secret) as session:
        pages = await walk(session, tool, key, limit=200)
        assert len(pages) > 3
        found = numbers_of(pages)
        total = pages[0]["total"]
        assert found == sorted(found) and len(set(found)) == len(found)
        assert all(page["owner"] == pages[0]["owner"] for page in pages)
        assert pages[0]["owner"]["address"].lower() == key.lower()
        assert len(found) == total
        ours = [
            item for page in pages for item in page["items"] if item["title"].startswith("Запись ")
        ]
        assert [item["title"] for item in ours] == [f"Запись {n}" for n in range(ENTRIES + SHORT)]
        for item in ours[:ENTRIES]:
            expected = body_of(int(item["title"].split()[1]))
            if len(expected) > ENTRY_BODY.hard:
                assert item["body_truncated"] is True and item["body_length"] == len(expected)
                assert item["body"] == expected[: ENTRY_BODY.hard]
            else:
                assert "body_truncated" not in item and item["body"] == expected
        assert all("project_key" not in item and "seq" not in item for item in ours)


@pytest.mark.parametrize("tool", TOOLS)
async def test_last_page_gives_the_newest_and_walks_back(
    tool: str,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key = await filled(db_session, main_actor, project, tool)
    async with mcp_session(main_secret) as session:
        first = await call(session, tool, key=key, page="last", limit=10)
        total = first["total"]
        assert [item["no"] for item in first["items"]] == list(range(total - 9, total + 1))
        assert first["shown"] == 10 and first["after"] == 0 and first["next_cursor"] is None
        assert first["before"] == total - 10 and first["prev_cursor"] is not None
        # Назад по `prev_cursor`: каждая страница выше предыдущей, вместе — всё дело.
        pages = [first]
        while pages[-1]["prev_cursor"] is not None:
            pages.append(
                await call(session, tool, key=key, limit=100, cursor=pages[-1]["prev_cursor"])
            )
        for page in pages:
            nos = [item["no"] for item in page["items"]]
            assert nos == sorted(nos)
            assert page["before"] + page["shown"] + page["after"] == total
        for newer, older in pairwise(pages):
            assert older["items"][-1]["no"] + 1 == newer["items"][0]["no"]
        assert sorted(numbers_of(pages)) == list(range(1, total + 1))


@pytest.mark.parametrize("tool", TOOLS)
async def test_desc_order_reads_from_the_newest(
    tool: str,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key = await filled(db_session, main_actor, project, tool)
    async with mcp_session(main_secret) as session:
        pages = await walk(session, tool, key, order="desc", limit=200)
        found = numbers_of(pages)
        assert found == sorted(found, reverse=True)
        assert found == list(range(pages[0]["total"], 0, -1))
        last = await call(session, tool, key=key, order="desc", page="last", limit=5)
        assert [item["no"] for item in last["items"]] == [5, 4, 3, 2, 1]
        assert last["after"] == 0 and last["next_cursor"] is None


@pytest.mark.parametrize("tool", TOOLS)
async def test_the_default_is_the_first_entries_for_every_owner(
    tool: str,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key = await filled(db_session, main_actor, project, tool)
    async with mcp_session(main_secret) as session:
        first = await call(session, tool, key=key)
        assert first["items"][0]["no"] == 1 and first["before"] == 0
        assert first["prev_cursor"] is None
        if tool == "get_discussion_case":
            assert first["items"][0]["type"] == "created"
            assert first["owner"] == {"address": key, "title": "Обсуждение"}


async def test_an_at_condition_keeps_entries_from_the_moment_in_both_orders(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key = await filled(db_session, main_actor, project, "get_project_case")
    base = datetime(2026, 1, 1, tzinfo=UTC)
    numbers = await db_session.scalars(select(Entry.no).where(Entry.project_id == project.id))
    # Записи по одной минуте: номер n подан в минуту n, так граница видна точно.
    # Записи неизменны, и триггер на время правки времени снят — как в других тестах журнала.
    await db_session.execute(text("ALTER TABLE entries DISABLE TRIGGER entries_immutable"))
    for no in numbers.all():
        await db_session.execute(
            update(Entry)
            .where(Entry.project_id == project.id, Entry.no == no)
            .values(created_at=base + timedelta(minutes=no))
        )
    await db_session.execute(text("ALTER TABLE entries ENABLE TRIGGER entries_immutable"))
    await db_session.commit()
    query = f'at: >= "{(base + timedelta(minutes=100)).isoformat()}"'
    async with mcp_session(main_secret) as session:
        forward = await walk(session, "get_project_case", key, query=query, limit=200)
        found = numbers_of(forward)
        assert found[0] == 100 and found == list(range(100, found[-1] + 1))
        assert forward[0]["total"] == len(found)
        back = await walk(session, "get_project_case", key, query=query, order="desc", limit=100)
        assert sorted(numbers_of(back)) == found
        assert back[0]["items"][0]["no"] == found[-1]
        none = await call(
            session,
            "get_project_case",
            key=key,
            query=f'at: > "{(base + timedelta(days=2000)).isoformat()}"',
        )
        assert none["items"] == [] and none["next_cursor"] is None and none["total"] == 0


async def test_a_decision_carries_its_standing(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    old = await case_service.append_project_entry(
        db_session, project, actor=main_actor, type=EntryType.DECISION, title="Старое"
    )
    new = await case_service.append_project_entry(
        db_session,
        project,
        actor=main_actor,
        type=EntryType.DECISION,
        title="Новое",
        supersedes=[old.no],
    )
    await case_service.append_project_entry(
        db_session, project, actor=main_actor, type=EntryType.NOTE, title="Заметка"
    )
    await db_session.commit()
    async with mcp_session(main_secret) as session:
        result = await call(session, "get_project_case", key=project.key, page="last", limit=3)
        by_title = {item["title"]: item for item in result["items"]}
        assert by_title["Старое"]["status"] == "superseded"
        assert by_title["Старое"]["superseded_by"] == new.no
        assert by_title["Новое"]["status"] == "in_force"
        assert "status" not in by_title["Заметка"]
        assert "superseded_by" not in by_title["Заметка"]


async def test_unknown_owners_are_refused(
    mcp_session: Connect, main_secret: str, project: Project
) -> None:
    async with mcp_session(main_secret) as session:
        for tool, key in (
            ("get_project_case", "NOPE"),
            ("get_area_case", f"{project.key}/nope"),
            ("get_discussion_case", f"{project.key}~9999"),
        ):
            assert (await session.call_tool(tool, {"key": key})).is_error
