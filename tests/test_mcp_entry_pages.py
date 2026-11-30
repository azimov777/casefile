"""Обход страниц записей дела тремя инструментами MCP (TRK-808, программа TRK-804).

`read_entries`, `read_project_entries` и `wait_journal` отдают страницу записей с телами.
Прежние записи в базе бывают до 65 536 знаков (`MAX_ENTRY_BODY_LENGTH`), новые не длиннее
H = 6 600: тело режется по H с признаком, остаток читается `body_from`. Страница кончается
перед записью, с которой ответ вышел бы за предел, и несёт меньше `limit` записей.

Данные идут сервисами, мимо проверки пределов MCP: через `add_entry` MCP тела по 65 536 не
подшить, а читать их агенту приходится.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Project
from app.domain.case import MAX_ENTRY_BODY_LENGTH, EntryType
from app.domain.write_limits import ENTRY_BODY
from app.mcp.response_size import RESPONSE_LIMIT, compact_json, length
from app.services import areas as areas_service
from app.services import case as case_service
from app.services.auth import Actor
from conftest import Connect, call, make_task

ENTRIES = 310
PAGE = 200

#: Прежние записи: до 65 536 знаков, и несколько записей, у которых ещё и ссылки — пятьдесят
#: адресов по 2 000 знаков, предел домена до MCP.
LONG_URL = "https://example.org/" + "a" * 1_970


def body_of(number: int) -> str:
    """Тело записи `number`: по длине четыре вида, каждое тело своё по началу и по хвосту."""
    size = (MAX_ENTRY_BODY_LENGTH, ENTRY_BODY.hard, 4_000, 120)[number % 4]
    mark = f"[{number}]"
    return (mark + "данные " * size)[: size - len(mark)] + mark


def answer_length(result: dict[str, Any]) -> int:
    return length(compact_json(result))


Reader = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


async def walk(read: Reader, *, step: Callable[[dict[str, Any]], dict[str, Any]]) -> list[dict]:
    """Все записи по `next_cursor`; каждая страница в пределе ответа."""
    items: list[dict] = []
    arguments: dict[str, Any] = {}
    pages = 0
    while True:
        result = await read(arguments)
        assert answer_length(result) <= RESPONSE_LIMIT, answer_length(result)
        assert result["items"], "страница без записей"
        items.extend(result["items"])
        pages += 1
        arguments = step(result)
        if arguments is None:
            break
    assert pages > 3, "обход шёл не по страницам"
    return items


async def full_body(read: Reader, item: dict[str, Any], address: dict[str, Any]) -> str:
    """Тело записи целиком: страницами `body_from` по номеру записи."""
    body = item["body"]
    if not item.get("body_truncated"):
        return body
    total = item["body_length"]
    while len(body) < total:
        result = await read({**address, "nos": [item["no"]], "body_from": len(body)})
        (part,) = result["items"]
        assert part["body_length"] == total
        assert part["body"], "дочитывание не двигается"
        assert len(part["body"]) <= ENTRY_BODY.hard
        body += part["body"]
    return body


def check_items(items: list[dict], key: str, count: int) -> None:
    numbers = [item[key] for item in items]
    assert numbers == sorted(numbers) and len(set(numbers)) == len(numbers), "порядок или повтор"
    assert len(numbers) == count


async def check_bodies(read: Reader, items: list[dict], address: Callable[[dict], dict]) -> None:
    """Тело равно хранимому знак в знак: каждое обрезанное сверено по нескольким записям."""
    checked = 0
    for item in items:
        if not item["title"].startswith("Запись "):
            continue
        number = int(item["title"].split()[1])
        expected = body_of(number)
        if number % 4 == 1 and number > 8:
            assert not item.get("body_truncated"), "тело H знаков обрезано"
            assert item["body"] == expected
            continue
        if number % 4 == 0 and checked < 4:
            assert item["body_truncated"] is True
            assert item["body_length"] == len(expected)
            assert item["body"] == expected[: ENTRY_BODY.hard]
            assert await full_body(read, item, address(item)) == expected
            checked += 1
    assert checked == 4


async def test_read_entries_walks_every_entry_once(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    task = await make_task(
        db_session, actor=main_actor, project=project, title="Дело", description="Дело страниц"
    )
    key = task.key
    for number in range(ENTRIES):
        await case_service.add_entry(
            db_session,
            task,
            actor=main_actor,
            type=EntryType.NOTE,
            title=f"Запись {number}",
            body=body_of(number),
            refs=[LONG_URL + f"/{n}" for n in range(50)] if number == 5 else (),
        )
    await db_session.commit()
    async with mcp_session(main_secret) as session:

        async def read(arguments: dict[str, Any]) -> dict[str, Any]:
            return await call(session, "read_entries", key=key, limit=PAGE, **arguments)

        def step(result: dict[str, Any]) -> dict[str, Any] | None:
            cursor = result["next_cursor"]
            return None if cursor is None else {"cursor": cursor}

        items = await walk(read, step=step)
        check_items(items, "no", len(items))
        ours = [item for item in items if item["title"].startswith("Запись ")]
        assert [item["title"] for item in ours] == [f"Запись {n}" for n in range(ENTRIES)]
        await check_bodies(read, ours, lambda item: {})
        fat = ours[5]
        assert len(fat["refs"]) == 50
        assert fat["refs_truncated"] is True and all(len(r["ref"]) < 2_000 for r in fat["refs"])


async def test_read_project_entries_walks_every_entry_once(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    area = await areas_service.create_area(
        db_session, actor=main_actor, address=f"{project.key}/pages", title="Страницы"
    )
    address = f"{project.key}/pages"
    for number in range(ENTRIES):
        await case_service.append_project_entry(
            db_session,
            area,
            actor=main_actor,
            type=EntryType.NOTE,
            title=f"Запись {number}",
            body=body_of(number),
        )
    await db_session.commit()
    async with mcp_session(main_secret) as session:

        async def read(arguments: dict[str, Any]) -> dict[str, Any]:
            return await call(session, "read_project_entries", key=address, limit=PAGE, **arguments)

        def step(result: dict[str, Any]) -> dict[str, Any] | None:
            cursor = result["next_cursor"]
            return None if cursor is None else {"cursor": cursor}

        items = await walk(read, step=step)
        check_items(items, "no", len(items))
        ours = [item for item in items if item["title"].startswith("Запись ")]
        assert len(ours) == ENTRIES
        await check_bodies(read, ours, lambda item: {})


async def test_wait_journal_walks_every_entry_once(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    task = await make_task(
        db_session, actor=main_actor, project=project, title="Лента", description="Лента страниц"
    )
    key = task.key
    for number in range(ENTRIES):
        await case_service.add_entry(
            db_session,
            task,
            actor=main_actor,
            type=EntryType.NOTE,
            title=f"Запись {number}",
            body=body_of(number),
        )
    await db_session.commit()
    async with mcp_session(main_secret) as session:

        async def read(arguments: dict[str, Any]) -> dict[str, Any]:
            return await call(
                session,
                "wait_journal",
                task=key,
                limit=PAGE,
                timeout=0,
                **{"after": 0, **arguments},
            )

        def step(result: dict[str, Any]) -> dict[str, Any] | None:
            # Следующий вызов — по `seq` последней отданной записи, не по курсору.
            if result["next_cursor"] is None:
                return None
            return {"after": result["items"][-1]["seq"]}

        items = await walk(read, step=step)
        check_items(items, "seq", len(items))
        ours = [item for item in items if item["title"].startswith("Запись ")]
        assert [item["title"] for item in ours] == [f"Запись {n}" for n in range(ENTRIES)]
        truncated = [item for item in ours if item.get("body_truncated")]
        assert truncated and all(item["body_length"] > ENTRY_BODY.hard for item in truncated)
        assert all(
            item["body"] == body_of(int(item["title"].split()[1]))
            for item in ours
            if not item.get("body_truncated")
        )
        # Остаток читают по адресу записи в деле задачи.
        item = truncated[0]
        rest = await call_read(main_secret, mcp_session, key, item)
        assert rest == body_of(int(item["title"].split()[1]))


async def call_read(secret: str, connect: Connect, key: str, item: dict[str, Any]) -> str:
    async with connect(secret) as session:
        body = item["body"]
        while len(body) < item["body_length"]:
            result = await call(
                session, "read_entries", key=key, nos=[item["no"]], body_from=len(body)
            )
            body += result["items"][0]["body"]
        return body
