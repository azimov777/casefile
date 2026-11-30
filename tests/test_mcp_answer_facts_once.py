"""Один факт в одном ответе стоит один раз (TRK-890, TRK/mcp#85, правило 5).

Проверяется, что снятого дубля в ответе нет, а данные, что он нёс, читаются тем, что осталось,
и что описания инструментов называют вызов, которым дочитывается обрезанное или вынесенное.
"""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Project
from app.db.models.task import Task
from app.services import tasks as tasks_service
from app.services.auth import Actor
from conftest import Connect, call
from test_mcp_get_task_case import filled


@pytest.fixture
async def open_task(db_session: AsyncSession, task_actor: Actor, task: Task) -> Task:
    await tasks_service.transition_task(db_session, task, actor=task_actor, to="open")
    return task


async def test_the_task_answers_state_each_fact_once(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Статус задачи — `task.status`; переход в него — `from_status`; время сводки — признак
    `last_summary_at`; блокировка — число `state.blockers`; предупреждение — `state.warning`;
    дети — `state.children`."""
    key = open_task.key
    async with mcp_session(task_secret) as session:
        await call(session, "transition", key=key, to="in_progress")
        await call(
            session,
            "add_summary",
            key=key,
            done="Сделано",
            remaining="Осталось",
            blockers="Ничего",
            next_step="Шаг",
        )
        full = await call(session, "get_task", key=key)
        brief = await call(session, "get_task_brief", key=key)

    for answer in (full, brief):
        assert answer["task"]["status"] == "in_progress"
        assert "status" not in answer["state"]
        assert "to_status" not in answer["state"]["last_transition"]
        assert answer["state"]["last_transition"]["from_status"] == "open"
        assert "at" not in answer["state"]["last_summary"]
        assert answer["features"]["last_summary_at"] is not None
        assert answer["state"]["blockers"] == 0
        assert not {"blocked", "open_warnings"} & answer["features"].keys()
        assert "after_summary" not in answer["state"]
    assert "child_count" not in full["relations"]
    assert full["state"]["children"] == {}


async def test_the_search_row_keeps_the_whole_features(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """В строке поиска `state` нет, и `blocked` и `open_warnings` остаются в `features`."""
    async with mcp_session(task_secret) as session:
        found = await call(session, "search_tasks", project=["TRK"], fields=["features"])
    features = found["items"][0]["features"]
    assert {"blocked", "open_warnings"} <= features.keys()


async def test_the_header_summary_is_absent_on_a_page_that_shows_it_whole(
    db_session: AsyncSession,
    mcp_session: Connect,
    task_secret: str,
    task_actor: Actor,
    project: Project,
) -> None:
    """Сводка стоит в `items` или в шапке, но не в обоих местах ответа."""
    key = await filled(db_session, task_actor, project, summary=True)
    async with mcp_session(task_secret) as session:
        first = await call(session, "get_task_case", key=key)
        last = await call(session, "get_task_case", key=key, page="last")

    assert first["summary"] is not None
    assert all(item["type"] != "summary" for item in first["items"])
    assert any(item["type"] == "summary" for item in last["items"])
    assert last["summary"] is None


async def tool_descriptions(session: Any) -> dict[str, str]:
    return {tool.name: tool.description or "" for tool in (await session.list_tools()).tools}


async def test_descriptions_name_the_reader_of_questions_and_of_the_cut_body(
    mcp_session: Connect, task_secret: str
) -> None:
    """Открытые вопросы читает `list_discussions(task=…)`, а не `list_task_entries(open=true)`,
    и каждое дело называет вызов, что дочитывает обрезанное тело."""
    async with mcp_session(task_secret) as session:
        described = await tool_descriptions(session)

    assert "list_discussions(task=key)" in described["get_task"]
    assert "open_questions" in described["get_task"].split("list_task_entries(key, open=true)")[0]
    assert "read_entries(key, nos=[no], body_from=" in described["get_task_case"]
    for name in ("get_discussion_case", "get_project_case", "get_area_case"):
        assert "read_project_entries(" in described[name], name
        assert "body_from" in described[name], name
