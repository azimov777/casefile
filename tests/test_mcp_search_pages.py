"""Страница `search_tasks` по бюджету знаков (TRK-809, программа TRK-804).

Тексты задач режутся на меньшем из `mcp_text_limit` и H поля (`TRK/mcp#89`), проверки — по
числу, длине и сумме, а страница кончается перед строкой, с которой ответ вышел бы за
`RESPONSE_LIMIT`. Обход по `next_cursor` отдаёт каждый ключ ровно один раз.
"""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Project
from app.domain.authors import Author, AuthorKind
from app.domain.write_limits import (
    MAX_TASK_CHECKS,
    TASK_CHECKS_TOTAL,
    TASK_CONTEXT,
    TASK_DESCRIPTION,
)
from app.mcp.response_size import RESPONSE_LIMIT, compact_json, length
from app.services import installation_settings as settings_service
from app.services.auth import Actor
from conftest import Connect, call, make_task

OWNER = Author(kind=AuthorKind.HUMAN, signature="owner")
TASKS = 260
FULL = 65_536


def section(number: int, name: str) -> str:
    return (f"{name} {number} " * (FULL // 8))[: FULL - 1] + "я"


@pytest.mark.parametrize("text_limit", ["2000", "100000"])
async def test_search_tasks_walks_every_task_once_within_the_limit(
    text_limit: str,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    for name, value in (("mcp_page_size", "200"), ("mcp_text_limit", text_limit)):
        await settings_service.set_setting(db_session, OWNER, name, value)
    keys = []
    for number in range(TASKS):
        task = await make_task(
            db_session,
            actor=main_actor,
            project=project,
            title=f"Задача {number}",
            description=section(number, "описание"),
            goal=section(number, "цель"),
            context=section(number, "контекст"),
            constraints=section(number, "ограничения"),
            output=section(number, "итог"),
            checks=["п" * 2_000] * 100,
        )
        keys.append(task.key)
    await db_session.commit()

    seen: list[str] = []
    pages = 0
    async with mcp_session(main_secret) as session:
        arguments: dict[str, Any] = {"project": [project.key], "fields": [], "limit": 200}
        while True:
            result = await call(session, "search_tasks", **arguments)
            pages += 1
            assert length(compact_json(result)) <= RESPONSE_LIMIT
            for item in result["items"]:
                seen.append(item["key"])
                assert "description_truncated" not in item
                assert len(item["description"]) <= TASK_DESCRIPTION.hard
                assert item["description_length"] == FULL
                assert len(item["context"]) <= TASK_CONTEXT.hard
                assert item["context_length"] == FULL
                assert len(item["checks"]) <= MAX_TASK_CHECKS
                assert sum(map(len, item["checks"])) <= TASK_CHECKS_TOTAL.hard
                assert item["checks_length"] == 200_000
            if result["next_cursor"] is None:
                break
            arguments = {**arguments, "cursor": result["next_cursor"]}
    assert pages > 3
    assert sorted(seen) == sorted(keys)
    assert len(seen) == len(set(seen))
