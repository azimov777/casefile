"""`get_task_case`: дело задачи подряд страницами (TRK-848, TRK-877, решение TRK~48#5).

Данные идут сервисами, мимо проверки пределов MCP: прежние записи в базе бывают до 65 536
знаков. Проверяется то, что обещает описание инструмента: каждая запись ровно один раз,
порядок от старых к новым (и с конца при `page: "last"`), тело равно хранимому знак в знак, обрезка
объявлена и дочитывается `read_entries`, страница не длиннее предела ответа.
"""

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Project
from app.domain.case import EntryType
from app.domain.write_limits import ENTRY_BODY
from app.mcp.response_size import RESPONSE_LIMIT
from app.services import case as case_service
from app.services.auth import Actor
from conftest import Connect, call, make_task
from test_mcp_entry_pages import ENTRIES, answer_length, body_of, full_body

PAGE = 200


async def filled(
    db_session: AsyncSession, actor: Actor, project: Project, *, summary: bool = False
) -> str:
    task = await make_task(
        db_session, actor=actor, project=project, title="Дело подряд", description="Дело"
    )
    for number in range(ENTRIES):
        await case_service.add_entry(
            db_session,
            task,
            actor=actor,
            type=EntryType.NOTE,
            title=f"Запись {number}",
            body=body_of(number),
        )
    if summary:
        await case_service.add_summary(
            db_session,
            task,
            actor=actor,
            done="Сделано " + "a" * 400,
            remaining="Осталось",
            blockers="Ничего " * 100,
            next_step="Шаг " * 100,
        )
    await db_session.commit()
    return task.key


async def walk(session: Any, key: str, **first: Any) -> list[dict[str, Any]]:
    """Все страницы: каждая в пределе ответа, непустая, с одной и той же шапкой."""
    pages: list[dict[str, Any]] = []
    arguments: dict[str, Any] = dict(first)
    while True:
        result = await call(session, "get_task_case", key=key, **arguments)
        assert answer_length(result) <= RESPONSE_LIMIT, answer_length(result)
        assert result["items"], "страница без записей"
        pages.append(result)
        if result["next_cursor"] is None:
            return pages
        arguments = {**first, "cursor": result["next_cursor"]}


async def read(session: Any, key: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return await call(session, "read_entries", key=key, **arguments)


async def test_the_case_comes_oldest_first_each_entry_once(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key = await filled(db_session, main_actor, project, summary=True)
    async with mcp_session(main_secret) as session:
        pages = await walk(session, key, limit=PAGE)
        assert len(pages) > 3
        items = [item for page in pages for item in page["items"]]
        numbers = [item["no"] for item in items]
        assert numbers == sorted(numbers) and len(set(numbers)) == len(numbers)
        total = pages[0]["total"]
        assert len(numbers) == total == numbers[-1]
        assert all(page["total"] == total and page["task"]["key"] == key for page in pages)
        # Краткая сводка на каждой странице, части короче записи.
        summary = pages[0]["summary"]
        assert summary["next_step"].endswith("…") and len(summary["next_step"]) <= 160
        # Сводка стоит либо в шапке, либо в `items` страницы, но не в обоих местах (TRK-890).
        for page in pages:
            shown = any(item["type"] == "summary" for item in page["items"])
            assert page["summary"] == (None if shown else summary)
        ours = [item for item in items if item["title"].startswith("Запись ")]
        assert [item["title"] for item in ours] == [f"Запись {n}" for n in range(ENTRIES)]
        checked = 0
        for item in ours:
            number = int(item["title"].split()[1])
            expected = body_of(number)
            assert "task_key" not in item and "seq" not in item
            if len(expected) > ENTRY_BODY.hard:
                assert item["body_truncated"] is True
                assert item["body_length"] == len(expected)
                assert item["body"] == expected[: ENTRY_BODY.hard]
                if checked < 3:
                    rest = await full_body(
                        lambda arguments: read(session, key, arguments),
                        item,
                        {},
                    )
                    assert rest == expected
                    checked += 1
            else:
                assert "body_truncated" not in item and item["body"] == expected
        assert checked == 3


async def test_last_page_walks_from_the_end_in_reading_order(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key = await filled(db_session, main_actor, project)
    async with mcp_session(main_secret) as session:
        first = await call(session, "get_task_case", key=key, page="last", limit=10)
        numbers = [item["no"] for item in first["items"]]
        # Страница по бюджету знаков: записей может быть меньше десяти, но это самые новые.
        assert numbers == list(range(numbers[0], first["total"] + 1)) and len(numbers) <= 10
        assert first["summary"] is None
        pages = [await call(session, "get_task_case", key=key, page="last", limit=100)]
        while pages[-1]["prev_cursor"] is not None:
            pages.append(
                await call(
                    session, "get_task_case", key=key, limit=100, cursor=pages[-1]["prev_cursor"]
                )
            )
        assert len(pages) > 3
        for page in pages:
            nos = [item["no"] for item in page["items"]]
            assert nos == sorted(nos)
            assert answer_length(page) <= RESPONSE_LIMIT
        # Страницы идут к старым: каждая целиком ниже предыдущей, вместе — всё дело.
        for newer, older in pairwise(pages):
            assert older["items"][-1]["no"] + 1 == newer["items"][0]["no"]
        everything = sorted(item["no"] for page in pages for item in page["items"])
        assert everything == list(range(1, pages[0]["total"] + 1))


async def test_an_at_condition_keeps_entries_from_the_date(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key = await filled(db_session, main_actor, project)
    async with mcp_session(main_secret) as session:
        future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        none = await call(session, "get_task_case", key=key, query=f'at: >= "{future}"')
        assert none["items"] == [] and none["next_cursor"] is None and none["total"] == 0
        past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        pages = await walk(session, key, query=f'at: >= "{past}"', limit=100)
        assert sum(len(page["items"]) for page in pages) == pages[0]["total"]
