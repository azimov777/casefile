"""`get_task`: форма ответа без описи и без поля `summary` (TRK-807, TRK~49#7, TRK-807#12).

Ответ несёт карточку, `state` с одной сводкой целиком и шапки пяти последних записей дела.
Тела и опись читает `get_task_case`; сводка в ответе — один раз и по пределам H (TRK/mcp#89).
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Project
from app.domain.case import EntryType
from app.domain.write_limits import SUMMARY_DONE, SUMMARY_NEXT_STEP
from app.mcp.response_size import RESPONSE_LIMIT, compact_json, length
from app.services import case as case_service
from app.services.auth import Actor
from conftest import Connect, call, make_task
from test_mcp_entry_pages import ENTRIES, body_of

#: Части сводки: каждая со своей уникальной строкой длиннее 160 знаков (не обрезка домена).
PARTS = {
    "done": "Сделано-" + "д" * 300,
    "remaining": "Осталось-" + "в" * 300,
    "blockers": "Помехи-" + "п" * 300,
    "next_step": "Шаг-" + "ш" * 300,
}


async def big_task(db_session: AsyncSession, actor: Actor, project: Project, **summary: str) -> str:
    """Задача с делом из `ENTRIES` записей, со сводкой в середине и записями после неё."""
    task = await make_task(
        db_session, actor=actor, project=project, title="Крупное дело", description="Описание"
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
    await case_service.add_summary(db_session, task, actor=actor, **{**PARTS, **summary})
    await db_session.commit()
    return task.key


async def test_the_answer_has_no_index_and_no_summary_field_and_five_headers(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key = await big_task(db_session, main_actor, project)
    async with mcp_session(main_secret) as session:
        package = await call(session, "get_task", key=key)
        case = await call(session, "get_task_case", key=key, page="last", limit=5)
        schema = {tool.name: tool.output_schema for tool in (await session.list_tools()).tools}

    assert "index" not in package and "summary" not in package
    assert set(schema["get_task"]["properties"]) >= {"state", "task", "last_entries"}
    assert not {"index", "summary"} & set(schema["get_task"]["properties"])
    assert length(compact_json(package)) <= RESPONSE_LIMIT

    rows = package["last_entries"]
    assert len(rows) == 5
    numbers = [row["no"] for row in rows]
    assert numbers == sorted(numbers) and numbers[-1] == case["total"]
    assert all("body" not in row and "payload" not in row for row in rows)
    assert [(row["no"], row["type"], row["title"]) for row in rows] == [
        (item["no"], item["type"], item["title"]) for item in case["items"]
    ]
    assert rows[-1]["type"] == "summary"


async def test_a_task_with_three_entries_has_three_headers_and_a_link_names_its_target(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    first = await make_task(
        db_session, actor=main_actor, project=project, title="Первая", description="Д"
    )
    second = await make_task(
        db_session, actor=main_actor, project=project, title="Вторая", description="Д"
    )
    await db_session.commit()
    async with mcp_session(main_secret) as session:
        await call(session, "link", key=first.key, kind="relates", other=second.key)
        package = await call(session, "get_task", key=first.key)

    rows = package["last_entries"]
    assert [row["type"] for row in rows] == ["created", "link_added"]
    assert rows[1]["target"]["key"] == second.key and rows[1]["target"]["title"] == "Вторая"


async def test_the_summary_is_whole_once_and_has_no_id(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key = await big_task(db_session, main_actor, project)
    async with mcp_session(main_secret) as session:
        package = await call(session, "get_task", key=key)
        entries = await call(session, "read_entries", key=key, types=["summary"])

    summary = package["state"]["last_summary"]
    assert "id" not in summary and "cut" not in summary
    assert summary["no"] == entries["items"][0]["no"]
    assert {name: summary[name] for name in PARTS} == PARTS
    assert "recent" not in package["state"] and "after_summary" not in package["state"]
    text = compact_json(package)
    for part in PARTS.values():
        assert text.count(part) == 1, part[:20]
    # Запись-сводка среди пяти последних несёт заголовок, а не части второй раз.
    assert package["last_entries"][-1]["type"] == "summary"


async def test_a_part_longer_than_its_limit_is_cut_and_named(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    long_done = "ж" * 5_000
    long_step = "ш" * (SUMMARY_NEXT_STEP.hard + 1)
    key = await big_task(db_session, main_actor, project, done=long_done, next_step=long_step)
    async with mcp_session(main_secret) as session:
        package = await call(session, "get_task", key=key)

    summary = package["state"]["last_summary"]
    assert summary["done"] == long_done[: SUMMARY_DONE.hard]
    assert summary["next_step"] == long_step[: SUMMARY_NEXT_STEP.hard]
    assert summary["cut"] == {"done": 5_000, "next_step": SUMMARY_NEXT_STEP.hard + 1}
    assert summary["remaining"] == PARTS["remaining"]
    # Остаток обрезанной части читается целиком: `read_entries` отдаёт нагрузку как есть.
    async with mcp_session(main_secret) as session:
        read = await call(session, "read_entries", key=key, nos=[summary["no"]])
    item = read["items"][0]
    assert item["payload"]["done"] == long_done and "payload_truncated" not in item


async def test_the_whole_task_is_collected_from_the_answer_and_the_calls_it_names(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    """Полнота: карточка и сводка из `get_task`, каждая запись дела — страницами `read_entries`."""
    key = await big_task(db_session, main_actor, project)
    async with mcp_session(main_secret) as session:
        package = await call(session, "get_task", key=key)
        seen: dict[int, dict[str, Any]] = {}
        cursor: str | None = None
        while True:
            arguments: dict[str, Any] = {"key": key, "cursor": cursor} if cursor else {"key": key}
            page = await call(session, "read_entries", **arguments)
            assert length(compact_json(page)) <= RESPONSE_LIMIT
            seen.update({item["no"]: item for item in page["items"]})
            cursor = page["next_cursor"]
            if cursor is None:
                break

    assert package["task"]["description"] == "Описание"
    assert sorted(seen) == list(range(1, len(seen) + 1)) and len(seen) >= ENTRIES + 2
    for item in seen.values():
        if item["type"] != "note":
            continue
        stored = body_of(int(item["title"].split()[-1]))
        if item.get("body_truncated"):
            assert item["body_length"] == len(stored) and stored.startswith(item["body"])
        else:
            assert item["body"] == stored
    assert package["state"]["last_summary"]["done"] == PARTS["done"]
