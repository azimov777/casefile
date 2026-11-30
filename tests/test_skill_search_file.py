"""`skills/casefile-search/SKILL.md` — третий скил плагина: поиск и отбор (TRK-878).

Формат и запреты те же, что у `skills/casefile/` (`tests/test_skill_file.py`). Сверх них тест
сверяет текст с живым сервером: каждый вызов из раздела примеров исполняется на настоящем
MCP (ключи подставлены из тестовой базы), имена и коды ошибок есть в `tools/list` и
`docs/ERRORS.md`, а числа пределов `limit` — те, что сервер отдаёт в отказе.
"""

import ast
import json
import re
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Project
from app.domain.case import EntryType
from app.services import areas as areas_service
from app.services import case as case_service
from app.services import discussions as discussions_service
from app.services.auth import Actor
from conftest import Connect, make_task, refuse, tool_text
from test_skill_file import (
    CALL,
    CASEFILE_DESCRIPTION_LIMIT,
    DOWNLOAD_AND_RUN,
    QUOTED_WORD,
    SECURITY_MARKERS,
    SKILL_FILE,
    SNAKE,
    parse_frontmatter,
    words,
)

ROOT = Path(__file__).resolve().parents[1]
SEARCH_DIR = ROOT / "skills" / "casefile-search"
SEARCH_FILE = SEARCH_DIR / "SKILL.md"
ERRORS = ROOT / "docs" / "ERRORS.md"

#: Скил короче предела ответа `get_skill` (35 000 знаков), цель — не длиннее 12 000.
TARGET_LENGTH = 12_000


def text() -> str:
    return SEARCH_FILE.read_text(encoding="utf-8")


def example_calls() -> list[tuple[str, dict[str, Any]]]:
    """Вызовы из кодовых блоков раздела «Examples»: имя инструмента и аргументы."""
    body = text()
    section = body[body.index("## 3. Examples") : body.index("## 4.")]
    calls: list[tuple[str, dict[str, Any]]] = []
    for block in re.findall(r"```\n(.*?)```", section, re.S):
        for line in block.splitlines():
            if not line.strip():
                continue
            node = ast.parse(line.strip(), mode="eval").body
            assert isinstance(node, ast.Call) and isinstance(node.func, ast.Name), line
            calls.append(
                (node.func.id, {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords})
            )
    return calls


@pytest.fixture(scope="module")
def frontmatter() -> dict[str, str]:
    return parse_frontmatter(text())


def test_frontmatter_has_exactly_name_and_description(frontmatter: dict[str, str]) -> None:
    assert set(frontmatter) == {"name", "description"}
    assert frontmatter["name"] == "casefile-search" == SEARCH_DIR.name
    assert 0 < len(frontmatter["description"]) <= CASEFILE_DESCRIPTION_LIMIT


def test_skill_is_short_and_has_no_download_secrets_or_links() -> None:
    body = text()
    assert len(body) <= TARGET_LENGTH
    assert not [line for line in body.splitlines() if DOWNLOAD_AND_RUN.search(line)]
    assert not [line for line in body.splitlines() if SECURITY_MARKERS.search(line)]
    assert "https://" not in body and "/Users/" not in body


def test_the_casefile_skill_points_here_and_does_not_repeat_the_language() -> None:
    main = SKILL_FILE.read_text(encoding="utf-8")
    assert "`casefile-search`" in main
    for repeated in ("`prev_cursor` goes back", 'order="desc"', 'page="last"', "body_from"):
        assert repeated not in main, repeated
    assert 'list_discussions(task="TRK-42")' in main


def test_the_examples_are_there() -> None:
    calls = example_calls()
    assert len(calls) >= 12
    assert {"search_tasks", "get_task_case", "get_discussion_case"} <= {name for name, _ in calls}


async def test_every_name_and_code_is_served(mcp_session: Connect, main_secret: str) -> None:
    async with mcp_session(main_secret) as session:
        init = await session.initialize()
        tools = (await session.list_tools()).tools
    names = {tool.name for tool in tools}
    vocabulary = set(words([tool.model_dump(mode="json") for tool in tools]))
    vocabulary |= set(re.findall(r"[a-z][a-z0-9_]*", init.instructions or ""))
    body = text()
    called = set(CALL.findall(body)) - {"empty"}  # `empty()` — слово языка запросов
    assert called <= names, called - names
    named = set(SNAKE.findall(body)) | set(QUOTED_WORD.findall(body))
    codes = set(re.findall(r"^\| `([a-z_]+)` \|", ERRORS.read_text(encoding="utf-8"), re.M))
    # Причина отказа `invalid_cursor`: не код, а `details.reason`, её отдаёт `case_window.py`.
    reasons = {"cursor_mismatch"}
    assert all(r in (ROOT / "app/services/case_window.py").read_text() for r in reasons)
    unknown = named - vocabulary - codes - reasons
    assert not unknown, f"в скиле имена, которых сервер не знает: {unknown}"
    refusals = {
        c
        for c in named
        if c not in names and (c.startswith(("invalid_", "search_")) or c.endswith("_found"))
    }
    assert {"invalid_search_query", "invalid_cursor", "invalid_page_size"} <= refusals
    assert refusals <= codes, refusals - codes


async def test_the_examples_run_on_the_server(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    task = await make_task(
        db_session, actor=main_actor, project=project, title="Login form", description="d"
    )
    other = await make_task(
        db_session, actor=main_actor, project=project, title="Parent", description="d"
    )
    area = await areas_service.create_area(
        db_session, actor=main_actor, address=f"{project.key}/mcp", title="MCP"
    )
    disc = await discussions_service.create_discussion(
        db_session,
        actor=main_actor,
        project=project,
        title="Probe",
        opening=EntryType.NOTE,
        body="Start",
    )
    await case_service.append_project_entry(
        db_session, area, actor=main_actor, type=EntryType.DECISION, title="D", body="cursor"
    )
    decision = await case_service.append_project_entry(
        db_session, project, actor=main_actor, type=EntryType.DECISION, title="P", body="rule"
    )
    for number in range(8):
        await case_service.add_entry(
            db_session,
            task,
            actor=main_actor,
            type=EntryType.DECISION if number % 2 else EntryType.FINDING,
            title=f"Entry {number}",
            body="w",
        )
    await db_session.commit()
    swaps = {
        "TRK-42": task.key,
        "TRK-40": other.key,
        "TRK~7": disc.address,
        "TRK#15": f"{project.key}#{decision.no}",
    }
    assert project.key == "TRK" and area.address == "TRK/mcp"

    def swap(value: Any) -> Any:
        if isinstance(value, str):
            for old, new in swaps.items():
                value = value.replace(old, new)
        return value

    async with mcp_session(main_secret) as session:
        for name, arguments in example_calls():
            result = await session.call_tool(name, {k: swap(v) for k, v in arguments.items()})
            assert not result.is_error, f"{name}({arguments}): {tool_text(result)}"


async def test_the_slips_are_refused_the_way_the_skill_says(
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    task = await make_task(
        db_session, actor=main_actor, project=project, title="Slip", description="d"
    )
    key = task.key
    for number in range(3):
        await case_service.add_entry(
            db_session, task, actor=main_actor, type=EntryType.NOTE, title=f"N{number}"
        )
    await db_session.commit()
    async with mcp_session(main_secret) as session:
        for tool, arguments, code in (
            ("search_tasks", {"query": "status in (open, done)"}, "invalid_search_query"),
            ("search_tasks", {"query": "text: ~ two words"}, "invalid_search_query"),
            ("search_tasks", {"query": "assignee: !empty()"}, "invalid_search_query"),
            ("search_tasks", {"query": "bogus: 1"}, "search_field_unknown"),
            ("search_tasks", {"query": "project: NOPE"}, "search_value_invalid"),
            ("list_task_entries", {"key": key, "query": "type = decision"}, "invalid_search_query"),
            (
                "list_task_entries",
                {"key": key, "query": "type: ~ dec"},
                "search_operator_not_supported",
            ),
            ("get_task_case", {"key": key, "query": "in_force: true"}, "search_field_unknown"),
            ("get_task_case", {"key": key, "cursor": "zzz"}, "invalid_cursor"),
        ):
            result = await session.call_tool(tool, arguments)
            assert result.is_error, (tool, arguments, tool_text(result))
            assert code in tool_text(result), (tool, arguments, tool_text(result))
        first = json.loads(
            tool_text(await session.call_tool("get_task_case", {"key": key, "limit": 1}))
        )
        mismatch = await refuse(
            session,
            "get_task_case",
            key=key,
            limit=1,
            query="type: decision",
            cursor=first["next_cursor"],
        )
        assert "cursor_mismatch" in mismatch


@pytest.mark.parametrize(
    ("tool", "arguments", "maximum"),
    [
        ("list_task_entries", {"key": "{task}"}, 44),
        ("list_project_entries", {"key": "{project}"}, 44),
        ("list_discussions", {}, 48),
        ("list_task_links", {"key": "{task}"}, 97),
        ("get_task_case", {"key": "{task}"}, 200),
        ("read_entries", {"key": "{task}"}, 200),
        ("get_project_case", {"key": "{project}"}, 200),
        ("read_project_entries", {"key": "{project}"}, 200),
        ("search_tasks", {}, 200),
    ],
)
async def test_the_limits_in_the_skill_are_the_servers(
    tool: str,
    arguments: dict[str, str],
    maximum: int,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
    mcp_session: Connect,
    main_secret: str,
) -> None:
    task = await make_task(
        db_session, actor=main_actor, project=project, title="Limit", description="d"
    )
    task_key, project_key = task.key, project.key
    await db_session.commit()
    ready = {k: v.format(task=task_key, project=project_key) for k, v in arguments.items()}
    claimed = {44: "44 for", 48: "48 for", 97: "97 for", 200: "200 for"}[maximum]
    assert claimed in re.sub(r"\s+", " ", text())
    async with mcp_session(main_secret) as session:
        refusal = await refuse(session, tool, limit=maximum + 1, **ready)
        assert "invalid_page_size" in refusal and f'"max": {maximum}' in refusal
