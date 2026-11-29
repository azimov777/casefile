"""`list_task_entries`: опись дела задачи страницами без тел (TRK-867).

Проверяется то, ради чего инструмент заведён: обход по курсору не теряет и не дублирует
записи, число всех по отбору честное, длина страницы укладывается в предел, `open`
оставляет только неразобранное, а цель записи собрана по её виду.
"""

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.author import created_by_columns
from app.db.models.entry import Entry
from app.db.models.task import Task
from app.db.repositories import EntryRepository
from app.domain.authors import Author, AuthorKind
from app.domain.case import (
    HEADING_PAGE_LIMIT,
    EntryHeading,
    EntryTarget,
    EntryType,
    NoFacts,
    TargetKind,
    entry_target,
)
from app.domain.participants import PARTICIPANT_NAME_MAX as SIGNATURE_LIMIT
from app.mcp.tools.case.views import entry_row
from app.mcp.views import CountedPageView
from app.services import tasks as tasks_service
from app.services.auth import Actor
from conftest import Connect, call, refuse

#: Допуск окна для длины страницы: меньший из двух вариантов TRK~39#4 (TRK-857#15).
WINDOW = 35_000
ENTRIES = 320


@pytest.fixture
async def open_task(db_session: AsyncSession, task_actor: Actor, task: Task) -> Task:
    """Задача `TRK-1`, переведённая в `open`."""
    await tasks_service.transition_task(db_session, task, actor=task_actor, to="open")
    return task


def compact_length(value: dict[str, Any]) -> int:
    """Длина компактного JSON `structuredContent`: способ счёта TRK-857#15."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


async def test_the_walk_by_cursor_returns_every_entry_once_and_fits_the_window(
    db_session: AsyncSession, mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Дело из 300+ записей: каждый номер ровно один раз по возрастанию, `total` равен
    числу записей, ни одна страница не длиннее предела."""
    repository = EntryRepository(db_session)
    created_by = created_by_columns(open_task.created_by)
    long_title = "Длинное название записи " * 10
    for index in range(ENTRIES):
        no = await repository.allocate_no(open_task.id)
        await repository.add(
            Entry(
                task_id=open_task.id,
                no=no,
                type=EntryType.NOTE,
                title=f"{long_title}{index}"[:255],
                body="тело, которое в опись не попадает",
                payload={},
                **created_by,
            )
        )
    await db_session.flush()

    seen: list[int] = []
    pages: list[dict[str, Any]] = []
    async with mcp_session(task_secret) as session:
        cursor = None
        while True:
            arguments: dict[str, Any] = {"key": open_task.key, "limit": HEADING_PAGE_LIMIT}
            if cursor is not None:
                arguments["cursor"] = cursor
            result = await call(session, "list_task_entries", **arguments)
            pages.append(result)
            seen.extend(item["no"] for item in result["items"])
            cursor = result["next_cursor"]
            if cursor is None:
                break
        by_default = await call(session, "list_task_entries", key=open_task.key)
        refused = await refuse(
            session, "list_task_entries", key=open_task.key, limit=HEADING_PAGE_LIMIT + 1
        )

    total = pages[0]["total"]
    assert total >= ENTRIES and seen == list(range(1, total + 1))
    assert {page["total"] for page in pages} == {total}
    assert all(compact_length(page) <= WINDOW for page in pages)
    assert len(by_default["items"]) <= HEADING_PAGE_LIMIT
    assert "invalid_page_size" in refused
    assert all("body" not in item and "facts" not in item for item in pages[0]["items"])


async def test_open_keeps_only_the_remark_and_the_question_nobody_closed(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Два замечания, одно разобрано `resolve`; вопрос без ответа остаётся, отвеченный нет."""
    key = open_task.key
    async with mcp_session(task_secret) as session:
        first = await call(
            session, "add_entry", key=key, type="remark", title="Первое замечание", body="b"
        )
        second = await call(
            session, "add_entry", key=key, type="remark", title="Второе замечание", body="b"
        )
        await call(session, "resolve", key=key, remark_no=first["no"], outcome="fixed")
        listed = await call(session, "list_task_entries", key=key, open=True)
        everything = await call(session, "list_task_entries", key=key)

    assert [(item["no"], item["type"]) for item in listed["items"]] == [(second["no"], "remark")]
    assert listed["total"] == 1
    assert everything["total"] > listed["total"]


async def test_the_target_follows_the_type_of_the_entry(
    mcp_session: Connect,
    task_secret: str,
    open_task: Task,
) -> None:
    """Вердикт называет проверку, резолюция замечание, связь — ключ и название другой
    задачи; запись другого вида цели не несёт."""
    key = open_task.key
    async with mcp_session(task_secret) as session:
        neighbour = await call(
            session,
            "create_task",
            project="TRK",
            area="TRK/core",
            title="Соседняя задача",
            description="Описание",
        )
        await call(session, "link", key=key, kind="relates", other=neighbour["key"])
        await call(
            session,
            "add_verdict",
            key=key,
            check_no=1,
            outcome="passed",
            evidence="Прогон зелёный",
        )
        remark = await call(
            session, "add_entry", key=key, type="remark", title="Итог неверный", body="b"
        )
        await call(session, "resolve", key=key, remark_no=remark["no"], outcome="declined")
        listed = await call(session, "list_task_entries", key=key)
        narrowed = await call(session, "list_task_entries", key=key, types=["verdict"], after_no=1)

    rows = {item["type"]: item for item in listed["items"]}
    assert rows["link_added"]["target"] == {
        "kind": "task",
        "no": None,
        "key": neighbour["key"],
        "title": "Соседняя задача",
    }
    assert rows["verdict"]["target"]["kind"] == "check"
    assert rows["verdict"]["target"]["no"] == 1
    assert rows["resolution"]["target"]["kind"] == "remark"
    assert rows["resolution"]["target"]["no"] == remark["no"]
    assert rows["remark"]["target"] is None
    assert [item["type"] for item in narrowed["items"]] == ["verdict"]
    assert narrowed["total"] == 1


def test_the_largest_page_with_every_field_at_its_limit_fits_the_window() -> None:
    """Наибольший `limit` держит не таблица, а измерение: строка с названием 255, самой
    длинной подписью автора и целью на пределе (ключ задачи или адрес обсуждения и
    название 255), страницей `HEADING_PAGE_LIMIT` строк и курсором на пределе."""
    heading = EntryHeading(
        no=999_999,
        type=EntryType.LINK_ADDED,
        author=Author(kind=AuthorKind.AGENT, signature="я" * SIGNATURE_LIMIT),
        created_at=datetime(2026, 11, 29, 21, 45, 38, tzinfo=UTC),
        title="ы" * 255,
        facts=NoFacts(type=EntryType.NOTE),
        action_id=None,
    )
    targets = [
        EntryTarget(TargetKind.TASK, key="ABCDEFGHIJKLMNOP-999999", title="ю" * 255),
        EntryTarget(TargetKind.DISCUSSION, key="ABCDEFGHIJKLMNOP~999999", title="ю" * 255),
    ]
    worst = 0
    for target in targets:
        page = CountedPageView(
            items=[entry_row(heading, target) for _ in range(HEADING_PAGE_LIMIT)],
            next_cursor="c" * 170,
            total=999_999,
        )
        worst = max(worst, compact_length(page.model_dump(mode="json")))

    assert worst <= WINDOW, f"страница из {HEADING_PAGE_LIMIT} строк — {worst} знаков"
    assert entry_target(NoFacts(type=EntryType.NOTE)) is None


async def test_the_description_names_the_largest_page(
    mcp_session: Connect, task_secret: str
) -> None:
    """Наибольший `limit` назван в описании той же цифрой, что держит код."""
    async with mcp_session(task_secret) as session:
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}

    assert f"at most {HEADING_PAGE_LIMIT} here" in (tools["list_task_entries"].description or "")
