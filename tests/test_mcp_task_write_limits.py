"""Мягкие пределы записываемых полей MCP у задач, реестров, связей и файлов (TRK-874).

Продолжение `test_mcp_write_limits.py`: тот же механизм, другие инструменты. Каждое
свободное текстовое поле проверено на длинах S, S+1, H и H+1: до S пометки нет, до H
запись хранится знак в знак и ответ несёт `over_limit`, выше H отказ `too_long` и объект
не меняется. Поля точного предела: предел принимается, предел+1 отказывает. В `tools/list`
у каждого поля `maxLength` равен S или точному пределу, а число стоит в описании.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient

from app.db.models.project import Project
from app.domain import write_limits as wl
from conftest import Connect, call, refuse
from mcp import ClientSession
from test_mcp_write_limits import field_node, lengths, strings, with_field

#: Бюджет `get_task` при W = 35 000 (TRK-857#14).
GET_TASK_BUDGET = 13_271
CONTEXT = "Номер выдаёт `projects.next_task_number` последним"
Look = tuple[str, dict[str, Any]]


@dataclass(frozen=True)
class Case:
    """Одно поле одного инструмента."""

    tool: str
    field: str
    limit: wl.TextLimit
    #: Аргументы вызова по длине текста поля.
    build: Callable[[str], dict[str, Any]]
    #: Чем читать объект до и после вызова.
    look: Look
    #: Вызовы, которые готовят объект до проверки.
    setup: tuple[tuple[str, dict[str, Any]], ...] = ()
    #: Чем читать, что легло, если объект создаётся этим вызовом.
    look_after: Look | None = None
    char: str = "ж"

    @property
    def id(self) -> str:
        return f"{self.tool}.{self.field}"


@pytest.fixture
async def world(mcp_session: Connect, task_secret: str, project: Project) -> None:
    """Проект `TRK` с областями `core` и `other`, задача `TRK-1` в `backlog`, проект `OPS`."""
    del project
    async with mcp_session(task_secret) as session:
        await call(session, "create_project", key="TRK/other", title="Другая")
        await call(session, "create_project", key="OPS", title="Эксплуатация")
        await call(session, "create_project", key="OPS/core", title="Ядро")
        await call(
            session,
            "create_task",
            project="TRK",
            area="TRK/core",
            title="Задача под правку",
            description="Описание",
            assignee="owner",
            sections={
                "goal": "Цель",
                "context": CONTEXT,
                "constraints": "Ограничения",
                "output": "Выход",
                "checks": ["Первая проверка"],
            },
        )


TASK: Look = ("get_task", {"key": "TRK-1"})
TASK_CASE: Look = ("read_entries", {"key": "TRK-1", "limit": 200})
TRK_CASE: Look = ("read_project_entries", {"key": "TRK", "limit": 200})
OTHER_CASE: Look = ("read_project_entries", {"key": "TRK/other", "limit": 200})
NEW_TASK: Look = ("get_task", {"key": "TRK-2"})


def create_args(sections: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "project": "TRK",
        "area": "TRK/core",
        "title": "t",
        "description": "d",
        "sections": {
            "goal": "g",
            "context": "c",
            "constraints": "k",
            "output": "o",
            "checks": ["p"],
            **(sections or {}),
        },
    }


def create_case(path: str, limit: wl.TextLimit, name: str | None = None) -> Case:
    def build(text: str) -> dict[str, Any]:
        return with_field(lambda _: create_args(), path)(None, text)  # type: ignore[arg-type]

    return Case(
        "create_task",
        name or path,
        limit,
        build,
        look=("get_project", {"key": "TRK"}),
        look_after=NEW_TASK,
    )


def update_case(path: str, limit: wl.TextLimit, change: Callable[[str], dict[str, Any]]) -> Case:
    return Case(
        "update_task",
        path,
        limit,
        lambda text: {"key": "TRK-1", "changes": change(text)},
        look=TASK,
    )


def project_args(**fields: Any) -> dict[str, Any]:
    return {"key": "TRK-1", **fields}


CASES: list[Case] = [
    create_case("title", wl.TASK_TITLE),
    create_case("description", wl.TASK_DESCRIPTION),
    create_case("sections.goal", wl.TASK_GOAL),
    create_case("sections.context", wl.TASK_CONTEXT),
    create_case("sections.constraints", wl.TASK_CONSTRAINTS),
    create_case("sections.output", wl.TASK_OUTPUT),
    create_case("sections.checks.0", wl.TASK_CHECK, "sections.checks[0]"),
    update_case("changes.title", wl.TASK_TITLE, lambda t: {"title": t}),
    update_case("changes.description", wl.TASK_DESCRIPTION, lambda t: {"description": t}),
    update_case("changes.goal", wl.TASK_GOAL, lambda t: {"goal": t}),
    update_case("changes.context", wl.TASK_CONTEXT, lambda t: {"context": t}),
    update_case("changes.constraints", wl.TASK_CONSTRAINTS, lambda t: {"constraints": t}),
    update_case("changes.output", wl.TASK_OUTPUT, lambda t: {"output": t}),
    update_case("changes.checks[0]", wl.TASK_CHECK, lambda t: {"checks": [t]}),
    update_case("changes.check.text", wl.TASK_CHECK, lambda t: {"check": {"no": 1, "text": t}}),
    Case(
        "update_task",
        "changes.context",
        wl.TASK_CONTEXT,
        lambda text: {
            "key": "TRK-1",
            "changes": {"replace": {"field": "context", "old": CONTEXT, "new": text}},
        },
        look=TASK,
    ),
    Case(
        "transition",
        "reason",
        wl.REASON,
        lambda text: {"key": "TRK-1", "to": "open", "reason": text},
        look=TASK_CASE,
    ),
    Case(
        "move_task",
        "reason",
        wl.REASON,
        lambda text: {"key": "TRK-1", "project": "OPS", "area": "OPS/core", "reason": text},
        look=TASK_CASE,
    ),
    Case(
        "create_project",
        "title",
        wl.PROJECT_TITLE,
        lambda text: {"key": "NEW", "title": text},
        look=("list_projects", {}),
        look_after=("get_project", {"key": "NEW"}),
    ),
    Case(
        "create_project",
        "description",
        wl.PROJECT_DESCRIPTION,
        lambda text: {"key": "NEW", "title": "Новый", "description": text},
        look=("list_projects", {}),
        look_after=("get_project", {"key": "NEW"}),
    ),
    Case(
        "update_project",
        "title",
        wl.PROJECT_TITLE,
        lambda text: {"key": "TRK/other", "title": text},
        look=("get_project", {"key": "TRK/other"}),
    ),
    Case(
        "update_project",
        "description",
        wl.PROJECT_DESCRIPTION,
        lambda text: {"key": "TRK/other", "description": text},
        look=("get_project", {"key": "TRK/other"}),
    ),
    Case(
        "archive_project",
        "reason",
        wl.REASON,
        lambda text: {"key": "TRK/other", "reason": text},
        look=OTHER_CASE,
    ),
    Case(
        "restore_project",
        "reason",
        wl.REASON,
        lambda text: {"key": "TRK/other", "reason": text},
        look=OTHER_CASE,
        setup=(("archive_project", {"key": "TRK/other", "reason": "Пауза"}),),
    ),
    Case(
        "set_attribute",
        "value",
        wl.ATTRIBUTE_VALUE,
        lambda text: {"key": "TRK", "name": "repo", "value": text},
        look=("list_attributes", {"key": "TRK"}),
    ),
    Case(
        "set_attribute",
        "reason",
        wl.REASON,
        lambda text: {"key": "TRK", "name": "repo", "value": "новое", "reason": text},
        look=TRK_CASE,
        setup=(("set_attribute", {"key": "TRK", "name": "repo", "value": "старое"}),),
    ),
    Case(
        "remove_attribute",
        "reason",
        wl.REASON,
        lambda text: {"key": "TRK", "name": "repo", "reason": text},
        look=TRK_CASE,
        setup=(("set_attribute", {"key": "TRK", "name": "repo", "value": "значение"}),),
    ),
    Case(
        "register_participant",
        "description",
        wl.PARTICIPANT_DESCRIPTION,
        lambda text: {"kind": "agent", "name": "nightly_bot", "description": text},
        look=("list_participants", {}),
    ),
    Case(
        "update_participant",
        "description",
        wl.PARTICIPANT_DESCRIPTION,
        lambda text: {"name": "owner", "description": text},
        look=("list_participants", {}),
    ),
    Case(
        "link",
        "reason",
        wl.SEE_ALSO_REASON,
        lambda text: {"key": "TRK/core", "kind": "see_also", "other": "TRK/other", "reason": text},
        look=OTHER_CASE,
    ),
]

PARAMS = [
    pytest.param(case, label, length, id=f"{case.id}-{label}")
    for case in CASES
    for label, length in lengths(case.limit)
]


@pytest.mark.parametrize(("case", "label", "length"), PARAMS)
async def test_every_field_obeys_its_limit(
    mcp_session: Connect,
    task_secret: str,
    world: None,
    case: Case,
    label: str,
    length: int,
) -> None:
    """Контрольные длины: пометка в зоне, знак в знак, отказ выше H и объект без изменений."""
    del world
    text = case.char * length
    arguments = case.build(text)
    async with mcp_session(task_secret) as session:
        for tool, setup in case.setup:
            await call(session, tool, **setup)
        before = await look(session, case.look)
        if label in ("H+1", "over"):
            failure = await refuse(session, case.tool, **arguments)
            assert await look(session, case.look) == before
            assert "entry_fields_invalid" in failure
            assert f'"field": "{case.field}"' in failure
            assert '"reason": "too_long"' in failure
            assert f'"got": {length}' in failure
            assert f'"max": {case.limit.hard}' in failure
            assert f'"limit": {case.limit.soft}' in failure
            return
        response = await call(session, case.tool, **arguments)
        after = await look(session, case.look_after or case.look)

    assert text in strings(after), f"{case.id}: текст длины {length} не нашёлся в объекте"
    if label in ("S", "limit"):
        assert "over_limit" not in response
    else:
        assert response["over_limit"] == [
            {
                "field": case.field,
                "length": length,
                "limit": case.limit.soft,
                "over": length - case.limit.soft,
            }
        ]


async def look(session: ClientSession, where: Look) -> Any:
    tool, arguments = where
    return await call(session, tool, **arguments)


async def test_cases_cover_the_tools_of_the_task() -> None:
    """В таблице есть каждый инструмент с мягким пределом из задачи."""
    assert {case.tool for case in CASES} == {
        "create_task",
        "update_task",
        "transition",
        "move_task",
        "create_project",
        "update_project",
        "archive_project",
        "restore_project",
        "set_attribute",
        "remove_attribute",
        "register_participant",
        "update_participant",
        "link",
    }


# --- Проверки задачи: число и сумма ----------------------------------------------------


def with_checks(checks: list[str]) -> dict[str, Any]:
    return create_args({"checks": checks})


async def test_checks_are_counted_exactly(
    mcp_session: Connect, task_secret: str, world: None
) -> None:
    """Десять проверок принимаются, одиннадцать — `too_many` с пределом 10."""
    del world
    async with mcp_session(task_secret) as session:
        accepted = await call(session, "create_task", **with_checks(["p"] * 10))
        refused = await refuse(session, "create_task", **with_checks(["p"] * 11))
        updated = await refuse(session, "update_task", key="TRK-1", changes={"checks": ["p"] * 11})
    assert "over_limit" not in accepted
    for failure in (refused, updated):
        assert '"reason": "too_many"' in failure
        assert '"got": 11' in failure
        assert '"max": 10' in failure


@pytest.mark.parametrize(
    ("sizes", "label"),
    [
        ([600, 600, 600, 600], "S"),
        ([600, 600, 600, 601], "S+1"),
        ([660, 660, 660, 660], "H"),
        ([660, 660, 660, 661], "H+1"),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
async def test_the_sum_of_checks_has_its_own_limit(
    mcp_session: Connect, task_secret: str, world: None, sizes: list[int], label: str
) -> None:
    """Сумма проверок до S = 2 400 без пометки, до H = 2 640 с пометкой суммы, выше H отказ,
    хотя каждая проверка может быть в своём пределе."""
    del world
    total = wl.TASK_CHECKS_TOTAL
    checks = ["ж" * size for size in sizes]
    async with mcp_session(task_secret) as session:
        if label == "H+1":
            failure = await refuse(session, "create_task", **with_checks(checks))
            assert '"field": "sections.checks"' in failure
            assert f'"got": {sum(sizes)}' in failure
            assert f'"max": {total.hard}' in failure
            assert f'"limit": {total.soft}' in failure
            return
        response = await call(session, "create_task", **with_checks(checks))
    marks = response.get("over_limit", [])
    if label == "S":
        assert marks == []
    else:
        assert marks[-1] == {
            "field": "sections.checks",
            "length": sum(sizes),
            "limit": total.soft,
            "over": sum(sizes) - total.soft,
        }


async def test_one_edited_check_counts_against_the_whole_list(
    mcp_session: Connect, task_secret: str, world: None
) -> None:
    """`check` и `replace` проверяются по итогу: правка одной проверки толкает сумму через H."""
    del world
    async with mcp_session(task_secret) as session:
        await call(
            session,
            "update_task",
            key="TRK-1",
            changes={"checks": ["ж" * 660, "ж" * 660, "ж" * 660, "ж" * 600]},
        )
        failure = await refuse(
            session, "update_task", key="TRK-1", changes={"check": {"no": 4, "text": "ж" * 661}}
        )
        edited = await call(
            session, "update_task", key="TRK-1", changes={"check": {"no": 4, "text": "ж" * 660}}
        )
    assert '"field": "changes.checks"' in failure
    assert '"max": 2640' in failure
    assert [item["field"] for item in edited["over_limit"]] == [
        "changes.check.text",
        "changes.checks",
    ]


async def test_replace_checks_the_field_as_it_will_stand(
    mcp_session: Connect, task_secret: str, world: None
) -> None:
    """Короткий `new` в длинном поле не метится: длина считается по итогу, а не по `new`."""
    del world
    async with mcp_session(task_secret) as session:
        await call(
            session,
            "update_task",
            key="TRK-1",
            changes={"context": "Ю" * 500 + "ж" * 4_500},
        )
        shorter = await call(
            session,
            "update_task",
            key="TRK-1",
            changes={"replace": {"field": "context", "old": "Ю" * 500, "new": ""}},
        )
        await call(session, "update_task", key="TRK-1", changes={"context": "Я" + "ж" * 4_999})
        grown = await refuse(
            session,
            "update_task",
            key="TRK-1",
            changes={"replace": {"field": "context", "old": "Я", "new": "ж" * 401}},
        )
    assert "over_limit" not in shorter
    assert '"field": "changes.context"' in grown
    assert '"max": 5280' in grown


# --- Точные пределы --------------------------------------------------------------------


@dataclass(frozen=True)
class Exact:
    """Поле точного предела: предел принимается, предел+1 отказывает."""

    id: str
    tool: str
    limit: int
    build: Callable[[str], dict[str, Any]]
    char: str = "a"
    #: Отказ приходит из MCP кодом `too_long`, а не кодом домена.
    mcp_refusal: bool = False
    first: str = ""


EXACTS: list[Exact] = [
    Exact(
        "create_task.assignee",
        "create_task",
        64,
        lambda text: {**create_args(), "assignee": text},
    ),
    Exact(
        "update_task.assignee",
        "update_task",
        64,
        lambda text: {"key": "TRK-1", "changes": {"assignee": text}},
    ),
    Exact(
        "create_project.key",
        "create_project",
        16,
        lambda text: {"key": text, "title": "Проект"},
        char="A",
        first="A",
    ),
    Exact(
        "create_project.area",
        "create_project",
        32,
        lambda text: {"key": f"TRK/{text}", "title": "Область"},
        char="a",
    ),
    Exact(
        "register_participant.name",
        "register_participant",
        64,
        lambda text: {"kind": "agent", "name": text},
    ),
    Exact(
        "set_attribute.name",
        "set_attribute",
        64,
        lambda text: {"key": "TRK", "name": text, "value": "v"},
    ),
    Exact(
        "request_file_upload.name",
        "request_file_upload",
        255,
        lambda text: {"project": "TRK", "name": text},
    ),
    Exact(
        "request_file_upload.mime_type",
        "request_file_upload",
        255,
        lambda text: {"project": "TRK", "name": "a.bin", "mime_type": f"text/{text[5:]}"},
    ),
    Exact(
        "delete_files.query",
        "delete_files",
        255,
        lambda text: {"expected_count": 0, "query": text},
        mcp_refusal=True,
    ),
    Exact(
        "delete_files.mime_type",
        "delete_files",
        255,
        lambda text: {"expected_count": 0, "mime_type": text},
        mcp_refusal=True,
    ),
]


@pytest.mark.parametrize("exact", EXACTS, ids=lambda item: item.id)
@pytest.mark.parametrize("over", [False, True], ids=["limit", "over"])
async def test_exact_limits(
    mcp_session: Connect, task_secret: str, world: None, exact: Exact, over: bool
) -> None:
    """Предел принимается, предел+1 отказывает; у фильтров `delete_files` отказ — `too_long`."""
    del world
    length = exact.limit + (1 if over else 0)
    text = exact.first + exact.char * (length - len(exact.first))
    arguments = exact.build(text)
    async with mcp_session(task_secret) as session:
        if over:
            failure = await refuse(session, exact.tool, **arguments)
            if exact.mcp_refusal:
                assert '"reason": "too_long"' in failure
                assert f'"max": {exact.limit}' in failure
                assert f'"limit": {exact.limit}' in failure
        else:
            response = await call(session, exact.tool, **arguments)
            assert "over_limit" not in response


# --- Схема -----------------------------------------------------------------------------

#: Поле -> (инструмент, путь в схеме, число в описании). Для точных пределов без зоны.
SCHEMA_EXACT: list[tuple[str, str, int]] = [
    ("create_task", "assignee", 64),
    ("update_task", "changes.assignee", 64),
    ("register_participant", "name", 64),
    ("set_attribute", "name", 64),
    ("remove_attribute", "name", 64),
    ("request_file_upload", "name", 255),
    ("request_file_upload", "mime_type", 255),
    ("request_file_replace", "name", 255),
    ("request_file_replace", "mime_type", 255),
    ("delete_files", "query", 255),
    ("delete_files", "mime_type", 255),
]


async def test_tools_list_names_the_limit_of_every_field(
    mcp_session: Connect, task_secret: str
) -> None:
    """У каждого поля `maxLength` равен S, число стоит в описании, описание называет зону."""
    async with mcp_session(task_secret) as session:
        listed = {tool.name: tool for tool in (await session.list_tools()).tools}
    seen: set[tuple[str, str]] = set()
    for case in CASES:
        if (case.tool, case.field) in seen:
            continue
        seen.add((case.tool, case.field))
        path = case.field
        node = field_node(listed[case.tool].input_schema, path)
        assert node["maxLength"] == case.limit.soft, case.id
        if path.endswith("[0]"):
            continue  # у элемента списка описания нет: число проверок и длина — у списка
        assert f"up to {case.limit.soft} characters" in node["description"], case.id
        assert ("over_limit" in node["description"]) == case.limit.has_zone, case.id
    for tool, path, number in SCHEMA_EXACT:
        node = field_node(listed[tool].input_schema, path)
        assert node["maxLength"] == number, (tool, path)
        assert f"{number} characters" in node["description"], (tool, path)
        assert "over_limit" not in node["description"], (tool, path)
    key = field_node(listed["create_project"].input_schema, "key")
    assert key["maxLength"] == 16 + 1 + 32
    assert "up to 16 characters" in key["description"]
    assert "up to 32 characters" in key["description"]
    checks = field_node(listed["create_task"].input_schema, "sections.checks")
    assert checks["maxItems"] == wl.MAX_TASK_CHECKS
    assert field_node(listed["create_task"].input_schema, "sections.checks[0]")["maxLength"] == 600
    assert field_node(listed["update_task"].input_schema, "changes.checks")["maxItems"] == 10


async def test_a_section_one_over_the_limit_is_not_refused_by_the_argument_parser(
    mcp_session: Connect, task_secret: str, world: None
) -> None:
    """`update_task` с разделом S+1 доходит до записи: разбор аргументов его не отклоняет."""
    del world
    soft = wl.TASK_CONTEXT.soft
    async with mcp_session(task_secret) as session:
        response = await call(
            session, "update_task", key="TRK-1", changes={"context": "ж" * (soft + 1)}
        )
    assert response["over_limit"][0]["over"] == 1


# --- Бюджет `get_task` и REST ----------------------------------------------------------


def test_the_hard_limits_of_the_task_texts_fit_the_get_task_budget() -> None:
    """Сумма H названия, описания, четырёх разделов и всех проверок не больше бюджета."""
    total = (
        wl.TASK_TITLE.hard
        + wl.TASK_DESCRIPTION.hard
        + wl.TASK_GOAL.hard
        + wl.TASK_CONTEXT.hard
        + wl.TASK_CONSTRAINTS.hard
        + wl.TASK_OUTPUT.hard
        + wl.TASK_CHECKS_TOTAL.hard
    )
    assert total == 13_235
    assert total <= GET_TASK_BUDGET
    assert wl.TASK_CHECK.hard * wl.MAX_TASK_CHECKS > wl.TASK_CHECKS_TOTAL.hard


def test_hard_limits_are_a_tenth_above_the_visible_ones() -> None:
    """H = ⌊1,1·S⌋ у полей с зоной; у названия и значения атрибута H — хранение."""
    assert wl.TASK_TITLE.hard == wl.PROJECT_TITLE.hard == 255
    assert wl.PROJECT_DESCRIPTION.hard == 320
    assert wl.SEE_ALSO_REASON.hard == 200
    assert wl.ATTRIBUTE_VALUE.hard == 1_000
    for limit in (
        wl.TASK_DESCRIPTION,
        wl.TASK_GOAL,
        wl.TASK_CONTEXT,
        wl.TASK_CONSTRAINTS,
        wl.TASK_OUTPUT,
        wl.TASK_CHECK,
        wl.TASK_CHECKS_TOTAL,
        wl.REASON,
        wl.PROJECT_DESCRIPTION,
        wl.SEE_ALSO_REASON,
        wl.PARTICIPANT_DESCRIPTION,
    ):
        assert limit.hard == wl.hard_limit(limit.soft)


async def test_rest_still_takes_a_long_context(auth_client: AsyncClient, project: Project) -> None:
    """Пределы человека прежние: контекст 8 000 знаков через REST принимается."""
    del project
    created = await auth_client.post(
        "/api/v1/tasks",
        json={
            "project": "TRK",
            "area": "TRK/core",
            "title": "Задача человека",
            "description": "Описание",
            "context": "ж" * 8_000,
        },
    )
    assert created.status_code in (200, 201), created.text
