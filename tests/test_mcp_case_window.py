"""Окно чтения дела (TRK-877): одна механика у восьми инструментов.

`get_task_case`, `get_discussion_case`, `get_project_case`, `get_area_case`, `list_task_entries`,
`list_project_entries`, `read_entries`, `read_project_entries` принимают `query`, `order`,
`page`, `limit`, `cursor` и отвечают числами `total`, `shown`, `before`, `after` и курсорами.
Курсор — позиция в данных с отпечатком запроса: два обхода не мешают друг другу, запись,
добавленная между страницами, не сбивает порядок, чужой курсор отказывает.
"""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Project
from app.domain.case import HEADING_PAGE_LIMIT, EntryType
from app.domain.entry_search import ENTRY_EXAMPLES
from app.domain.errors import (
    InvalidSearchQueryError,
    SearchFieldUnknownError,
    SearchOperatorNotSupportedError,
    SearchValueInvalidError,
)
from app.services import areas as areas_service
from app.services import case as case_service
from app.services import discussions as discussions_service
from app.services.auth import Actor
from app.services.entry_search import resolve_entry_query
from conftest import Connect, call, make_task, tool_text

COUNT = 66  # записей сверх служебных: больше шестидесяти у каждого владельца

#: Инструмент, ключ и признак, как фикстура строит его дело.
CASES = ("get_task_case", "get_discussion_case", "get_project_case", "get_area_case")
LISTS = (
    ("read_entries", "get_task_case"),
    ("list_task_entries", "get_task_case"),
    ("read_project_entries", "get_project_case"),
    ("list_project_entries", "get_project_case"),
)


async def fill(
    db_session: AsyncSession, actor: Actor, project: Project, kind: str
) -> tuple[str, int]:
    """Дело владельца вида `kind`: `COUNT` записей, у половины тип `finding`, автор `claude`."""
    if kind == "get_task_case":
        owner: Any = await make_task(
            db_session, actor=actor, project=project, title="Window", description="Window"
        )
        key = owner.key
        add: Any = case_service.add_entry
    elif kind == "get_discussion_case":
        owner = await discussions_service.create_discussion(
            db_session,
            actor=actor,
            project=project,
            title="Window",
            opening=EntryType.NOTE,
            body="Начало",
        )
        key = owner.address
        add = case_service.add_discussion_entry
    elif kind == "get_area_case":
        owner = await areas_service.create_area(
            db_session, actor=actor, address=f"{project.key}/window", title="Window"
        )
        key = owner.address
        add = case_service.append_project_entry
    else:
        owner, key, add = project, project.key, case_service.append_project_entry
    for number in range(COUNT):
        await add(
            db_session,
            owner,
            actor=actor,
            type=EntryType.FINDING
            if number % 2 and kind != "get_discussion_case"
            else EntryType.NOTE,
            title=f"Window {number}",
            body=f"word{number % 5} text",
        )
    await db_session.commit()
    return key, owner.id


def tool_key(tool: str, kind: str, key: str) -> dict[str, Any]:
    return {"key": key}


async def walk(
    session: Any, tool: str, first: dict[str, Any], *, step: int
) -> list[dict[str, Any]]:
    """Все страницы вперёд по `next_cursor` с теми же аргументами."""
    pages: list[dict[str, Any]] = []
    arguments = {**first, "limit": step}
    while True:
        result = await call(session, tool, **arguments)
        pages.append(result)
        if result["next_cursor"] is None:
            return pages
        arguments = {**first, "limit": step, "cursor": result["next_cursor"]}


def numbers(pages: list[dict[str, Any]]) -> list[int]:
    return [item["no"] for page in pages for item in page["items"]]


@pytest.mark.parametrize("kind", CASES)
async def test_the_same_mechanics_for_every_owner(
    kind: str,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key, _ = await fill(db_session, main_actor, project, kind)
    async with mcp_session(main_secret) as session:
        first = await call(session, kind, key=key, limit=10)
        total = first["total"]
        assert total >= COUNT and first["shown"] == 10 and first["before"] == 0
        assert first["prev_cursor"] is None and first["next_cursor"] is not None
        assert first["after"] == total - 10
        assert [item["no"] for item in first["items"]] == list(range(1, 11))

        last = await call(session, kind, key=key, page="last", limit=10)
        assert [item["no"] for item in last["items"]] == list(range(total - 9, total + 1))
        assert last["after"] == 0 and last["next_cursor"] is None and last["before"] == total - 10

        # Прямой обход: каждая запись ровно один раз, числа сходятся на каждой странице.
        pages = await walk(session, kind, {"key": key}, step=25)
        assert numbers(pages) == list(range(1, total + 1))
        for page in pages:
            assert page["before"] + page["shown"] + page["after"] == total
            assert page["total"] == total

        # `prev_cursor` ведёт назад на ту же страницу.
        second = await call(session, kind, key=key, limit=25, cursor=pages[0]["next_cursor"])
        back = await call(session, kind, key=key, limit=25, cursor=second["prev_cursor"])
        assert [item["no"] for item in back["items"]] == [item["no"] for item in pages[0]["items"]]

        # Порядок `desc`: от новых, `last` в нём — самые старые.
        newest = await call(session, kind, key=key, order="desc", limit=5)
        assert [item["no"] for item in newest["items"]] == list(range(total, total - 5, -1))
        oldest = await call(session, kind, key=key, order="desc", page="last", limit=5)
        assert [item["no"] for item in oldest["items"]] == [5, 4, 3, 2, 1]


@pytest.mark.parametrize(("tool", "kind"), LISTS)
async def test_the_readers_and_lists_share_the_window(
    tool: str,
    kind: str,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key, _ = await fill(db_session, main_actor, project, kind)
    async with mcp_session(main_secret) as session:
        first = await call(session, tool, key=key, limit=7)
        total = first["total"]
        assert first["shown"] == len(first["items"]) <= 7
        assert first["before"] == 0 and first["after"] == total - first["shown"]
        last = await call(session, tool, key=key, page="last", limit=7)
        assert last["items"][-1]["no"] == total and last["after"] == 0
        assert last["before"] == total - last["shown"]
        desc = await call(session, tool, key=key, order="desc", limit=7)
        assert desc["items"][0]["no"] == total
        nos = [item["no"] for item in desc["items"]]
        assert nos == sorted(nos, reverse=True)


@pytest.mark.parametrize(
    ("tool", "kind"),
    [
        *LISTS,
        ("get_task_case", "get_task_case"),
        ("get_project_case", "get_project_case"),
        ("get_area_case", "get_area_case"),
    ],
)
async def test_query_selects_by_type_author_time_and_text(
    tool: str,
    kind: str,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key, _ = await fill(db_session, main_actor, project, kind)
    async with mcp_session(main_secret) as session:
        everything = await walk(session, tool, {"key": key}, step=40)
        by_type = await walk(session, tool, {"key": key, "query": "type: finding"}, step=40)
        found = [item for page in by_type for item in page["items"]]
        assert found and {item["type"] for item in found} == {"finding"}
        assert by_type[0]["total"] == len(found) == COUNT // 2

        mixed = await walk(
            session,
            tool,
            {
                "key": key,
                "query": f'type: in finding, note and author: "{main_actor.author.signature}"',
            },
            step=40,
        )
        assert {item["type"] for page in mixed for item in page["items"]} == {"finding", "note"}
        both = await walk(
            session,
            tool,
            {"key": key, "query": "type: finding or type: note and text: ~ word1"},
            step=40,
        )
        assert all(
            item["title"].startswith("Window ") or item["type"] == "finding"
            for page in both
            for item in page["items"]
        )
        future = await call(session, tool, key=key, query='at: >= "2999-01-01T00:00:00Z"', limit=5)
        assert future["items"] == [] and future["total"] == 0 and future["next_cursor"] is None
        past = await call(session, tool, key=key, query='at: >= "2000-01-01"', limit=5)
        assert past["total"] == everything[0]["total"]
        by_text = await call(session, tool, key=key, query="text: ~ word3", limit=40)
        assert by_text["total"] > 0
        by_no = await call(session, tool, key=key, query="no: >= 5 and no: < 8", limit=40)
        assert [item["no"] for item in by_no["items"]] == [5, 6, 7]


async def test_query_gives_what_the_old_arguments_give(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key, _ = await fill(db_session, main_actor, project, "get_project_case")
    async with mcp_session(main_secret) as session:
        for tool in ("read_project_entries", "list_project_entries"):
            old = await call(session, tool, key=key, types=["finding"], text="word2", limit=40)
            new = await call(
                session, tool, key=key, query="type: finding and text: ~ word2", limit=40
            )
            assert [i["no"] for i in old["items"]] == [i["no"] for i in new["items"]]
            assert old["total"] == new["total"]
            # Прежний аргумент и `query` складываются по `and`.
            both = await call(
                session, tool, key=key, types=["finding"], query="text: ~ word2", limit=40
            )
            assert [i["no"] for i in both["items"]] == [i["no"] for i in old["items"]]
            forced = await call(session, tool, key=key, in_force=True, query="type: finding")
            assert forced["total"] == COUNT // 2
            in_query = await call(session, tool, key=key, query="in_force: true")
            assert in_query["total"] == COUNT // 2
            out = await call(session, tool, key=key, query="in_force: false")
            assert out["total"] == 0


async def test_in_force_is_unknown_in_a_task_case(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key, _ = await fill(db_session, main_actor, project, "get_task_case")
    async with mcp_session(main_secret) as session:
        for tool in ("get_task_case", "read_entries", "list_task_entries"):
            refused = await session.call_tool(tool, {"key": key, "query": "in_force: true"})
            assert refused.is_error and "search_field_unknown" in tool_text(refused)


@pytest.mark.parametrize("tool", ["get_task_case", "read_entries", "list_task_entries"])
async def test_a_bad_query_is_refused_with_the_codes_of_search_tasks(
    tool: str,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key, _ = await fill(db_session, main_actor, project, "get_task_case")
    async with mcp_session(main_secret) as session:
        for query, code in (
            ("type: (finding", "invalid_search_query"),
            ("type finding", "invalid_search_query"),
            ("colour: red", "search_field_unknown"),
            ("type: ~ find", "search_operator_not_supported"),
            ("type: summon", "search_value_invalid"),
            ("no: abc", "search_value_invalid"),
            ("author: empty()", "search_value_invalid"),
        ):
            refused = await session.call_tool(tool, {"key": key, "query": query})
            assert refused.is_error and code in tool_text(refused), (query, tool_text(refused))


def test_the_examples_of_the_description_resolve() -> None:
    for example in ENTRY_EXAMPLES:
        assert resolve_entry_query(example, supports_in_force=True) is not None, example
    with pytest.raises(InvalidSearchQueryError):
        resolve_entry_query("type:", supports_in_force=True)
    with pytest.raises(SearchFieldUnknownError):
        resolve_entry_query("in_force: true", supports_in_force=False)
    with pytest.raises(SearchOperatorNotSupportedError):
        resolve_entry_query("no: ~ 1", supports_in_force=True)
    with pytest.raises(SearchValueInvalidError):
        resolve_entry_query("at: yesterday", supports_in_force=True)


async def test_two_walks_with_different_queries_do_not_mix(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key, _ = await fill(db_session, main_actor, project, "get_task_case")
    async with mcp_session(main_secret) as session:
        first_args = {"key": key, "query": "type: finding", "limit": 6}
        second_args = {"key": key, "query": "type: note", "order": "desc", "limit": 9}
        first = await call(session, "get_task_case", **first_args)
        second = await call(session, "get_task_case", **second_args)
        seen_first = [item["no"] for item in first["items"]]
        seen_second = [item["no"] for item in second["items"]]
        # Чередование вызовов: у каждого обхода своя позиция, сервер ничего не помнит.
        while first["next_cursor"] or second["next_cursor"]:
            if first["next_cursor"]:
                first = await call(
                    session, "get_task_case", **first_args, cursor=first["next_cursor"]
                )
                seen_first += [item["no"] for item in first["items"]]
            if second["next_cursor"]:
                second = await call(
                    session, "get_task_case", **second_args, cursor=second["next_cursor"]
                )
                seen_second += [item["no"] for item in second["items"]]
        assert seen_first == sorted(set(seen_first)) and len(seen_first) == COUNT // 2
        assert seen_second == sorted(set(seen_second), reverse=True)
        assert len(seen_second) == COUNT // 2
        assert not set(seen_first) & set(seen_second)


async def test_an_entry_filed_between_pages_does_not_shift_the_walk(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key, _ = await fill(db_session, main_actor, project, "get_task_case")
    task = await db_session.scalar(
        __import__("sqlalchemy")
        .select(__import__("app.db.models.task", fromlist=["Task"]).Task)
        .where(__import__("app.db.models.task", fromlist=["Task"]).Task.key == key)
    )
    async with mcp_session(main_secret) as session:
        first = await call(session, "get_task_case", key=key, limit=20)
        await case_service.add_entry(
            db_session, task, actor=main_actor, type=EntryType.NOTE, title="Между страницами"
        )
        await db_session.commit()
        second = await call(
            session, "get_task_case", key=key, limit=20, cursor=first["next_cursor"]
        )
        assert [i["no"] for i in second["items"]] == list(range(21, 41))
        rest = await walk(session, "get_task_case", {"key": key}, step=200)
        assert rest[0]["items"][-1]["title"] == "Между страницами"
        # В обходе с конца новая запись — край, а пройденное не сдвигается.
        newest = await call(session, "get_task_case", key=key, page="last", limit=3)
        assert newest["items"][-1]["title"] == "Между страницами"


async def test_a_cursor_with_another_fingerprint_is_refused(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key, _ = await fill(db_session, main_actor, project, "get_task_case")
    async with mcp_session(main_secret) as session:
        page = await call(session, "get_task_case", key=key, query="type: note", limit=5)
        cursor = page["next_cursor"]
        for arguments in (
            {"key": key, "query": "type: finding"},  # другой запрос
            {"key": key, "query": "type: note", "order": "desc"},  # другой порядок
        ):
            refused = await session.call_tool("get_task_case", {**arguments, "cursor": cursor})
            assert refused.is_error and "cursor_mismatch" in tool_text(refused)
        other_tool = await session.call_tool(
            "read_entries", {"key": key, "query": "type: note", "cursor": cursor}
        )
        assert other_tool.is_error and "invalid_cursor" in tool_text(other_tool)
        # Размер страницы можно менять между страницами: `limit` в отпечаток не входит.
        again = await call(
            session, "get_task_case", key=key, query="type: note", cursor=cursor, limit=11
        )
        assert again["shown"] == 11


@pytest.mark.parametrize(
    ("tool", "kind", "largest"),
    [
        ("read_entries", "get_task_case", 200),
        ("get_task_case", "get_task_case", 200),
        ("read_project_entries", "get_project_case", 200),
        ("get_project_case", "get_project_case", 200),
        ("list_task_entries", "get_task_case", HEADING_PAGE_LIMIT),
        ("list_project_entries", "get_project_case", HEADING_PAGE_LIMIT),
    ],
)
async def test_the_largest_limit_is_named_and_one_works(
    tool: str,
    kind: str,
    largest: int,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key, _ = await fill(db_session, main_actor, project, kind)
    async with mcp_session(main_secret) as session:
        one = await call(session, tool, key=key, limit=1)
        assert one["shown"] == 1
        refused = await session.call_tool(tool, {"key": key, "limit": largest + 1})
        text = tool_text(refused)
        assert refused.is_error and "invalid_page_size" in text and str(largest) in text
        tools = {item.name: item for item in (await session.list_tools()).tools}
        described = tools[tool].input_schema["properties"]["limit"]["description"]
        assert f"to {largest}" in described


async def test_the_discussion_case_takes_a_query_too(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    key, _ = await fill(db_session, main_actor, project, "get_discussion_case")
    async with mcp_session(main_secret) as session:
        notes = await call(session, "get_discussion_case", key=key, query="type: note", limit=5)
        assert notes["total"] == COUNT + 1 and {i["type"] for i in notes["items"]} == {"note"}
        created = await call(session, "get_discussion_case", key=key, query="type: created")
        assert created["total"] == 1 and created["after"] == 0
        refused = await session.call_tool(
            "get_discussion_case", {"key": key, "query": "in_force: true"}
        )
        assert refused.is_error and "search_field_unknown" in tool_text(refused)
