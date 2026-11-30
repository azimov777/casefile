"""Мягкие пределы записываемых полей MCP (TRK-873, решение `TRK/mcp#89`).

Каждое свободное текстовое поле десяти инструментов дела и обсуждений проверено на длинах
S, S+1, H и H+1: до S пометки нет, до H запись хранится знак в знак и ответ несёт
`over_limit`, выше H отказ `too_long` и дело не растёт. Поля-идентификаторы имеют точный
предел: предел принимается, предел+1 отказывает. В `tools/list` у каждого поля `maxLength`
равен S и число стоит в описании, а разбор аргументов S+1 не отклоняет.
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

CLOSING = {
    "remaining": "nothing",
    "blockers": "nothing",
    "next_step": "no steps",
    "unmeasured": "nothing",
}
PASSED = [
    {"check_no": 1, "outcome": "passed", "evidence": "прогон"},
    {"check_no": 2, "outcome": "passed", "evidence": "линтер"},
]
OPTIONS = [{"label": "C" * 32, "text": "первый"}, {"label": "B", "text": "второй"}]


@dataclass
class World:
    """Что подготовлено до вызова: задача под закрытие, замечание и вопрос обсуждения."""

    task: str
    remark_no: int
    discussion: str
    question_no: int
    closable_discussion: str


@pytest.fixture
async def world(mcp_session: Connect, task_secret: str, project: Project) -> World:
    del project
    async with mcp_session(task_secret) as session:
        keys: list[str] = []
        for title in ("Задача под закрытие", "Задача обсуждения"):
            created = await call(
                session,
                "create_task",
                project="TRK",
                area="TRK/core",
                title=title,
                assignee="owner",
                description="Проверки пределов",
                sections={
                    "goal": "Цель",
                    "context": "Контекст",
                    "constraints": "Ограничения",
                    "output": "Выход",
                    "checks": ["первая", "вторая"],
                },
            )
            keys.append(str(created["key"]))
        task, other = keys
        for key in keys:
            await call(session, "transition", key=key, to="open")
        await call(session, "transition", key=task, to="in_progress")
        remark = await call(session, "add_entry", key=task, type="remark", title="Вышло не то")
        asked = await call(
            session,
            "ask",
            key=other,
            addressees=["owner"],
            title="Какой вариант?",
            options=OPTIONS,
        )
        # Второе обсуждение: вопрос в нём отвечен, и его можно закрыть.
        closable = await call(
            session, "ask", key=other, addressees=["owner"], title="Закрываемый вопрос"
        )
        await call(
            session,
            "answer",
            key=closable["discussion"],
            question_no=closable["no"],
            body="Ответ",
        )
    return World(
        task=task,
        remark_no=int(remark["no"]),
        discussion=str(asked["discussion"]),
        question_no=int(asked["no"]),
        closable_discussion=str(closable["discussion"]),
    )


def url(length: int) -> str:
    """Ссылка-URL заданной длины: форма, которую домен принимает без проверки существования."""
    head = "https://e.co/"
    return head + "a" * (length - len(head))


@dataclass(frozen=True)
class Case:
    """Одно поле одного инструмента."""

    tool: str
    field: str
    limit: wl.TextLimit
    #: Аргументы вызова по длине текста поля.
    build: Callable[[World, str], dict[str, Any]]
    #: Откуда читать дело после вызова: инструмент чтения и ключ владельца.
    reader: Callable[[World], tuple[str, str]]
    char: str = "ж"

    @property
    def id(self) -> str:
        return f"{self.tool}.{self.field}"

    def text(self, length: int) -> str:
        if self.field.endswith(("refs[0]", "refs")):
            return url(length)
        return self.char * length


def task_case(world: World) -> tuple[str, str]:
    return "read_entries", world.task


def project_case(world: World) -> tuple[str, str]:
    return "read_project_entries", "TRK"


def discussion_case(world: World) -> tuple[str, str]:
    return "read_project_entries", world.discussion


def closable_case(world: World) -> tuple[str, str]:
    return "read_project_entries", world.closable_discussion


def with_field(base: Callable[[World], dict[str, Any]], path: str) -> Callable[..., Any]:
    """Подставляет текст в поле `path`: имя, `a.b` или `a[0].b` вложенного аргумента."""

    def build(world: World, text: str) -> dict[str, Any]:
        arguments = base(world)
        parts = path.replace("]", "").replace("[", ".").split(".")
        node: Any = arguments
        for part in parts[:-1]:
            node = node[int(part)] if part.isdigit() else node[part]
        last = parts[-1]
        if last.isdigit():
            node[int(last)] = text
        else:
            node[last] = text
        return arguments

    return build


def entry_args(world: World) -> dict[str, Any]:
    return {"key": world.task, "type": "note", "title": "t", "body": "b", "refs": [url(20)]}


def project_args(world: World) -> dict[str, Any]:
    del world
    return {"key": "TRK", "type": "note", "title": "t", "body": "b", "refs": [url(20)]}


def summary_args(world: World) -> dict[str, Any]:
    return {
        "key": world.task,
        "done": "d",
        "remaining": "r",
        "blockers": "b",
        "next_step": "n",
    }


def verdict_args(world: World) -> dict[str, Any]:
    return {"key": world.task, "check_no": 1, "outcome": "passed", "evidence": "e"}


def resolve_args(world: World) -> dict[str, Any]:
    return {
        "key": world.task,
        "remark_no": world.remark_no,
        "outcome": "declined",
        "body": "Так и задумано",
    }


def close_args(world: World) -> dict[str, Any]:
    return {
        "key": world.task,
        "summary": {"done": "Закрыл", **CLOSING},
        "verdicts": [dict(item) for item in PASSED],
        "entries": [{"type": "artifact", "title": "Коммит", "body": "b", "refs": [url(20)]}],
    }


def ask_args(world: World) -> dict[str, Any]:
    return {
        "key": world.discussion,
        "addressees": ["owner"],
        "title": "Ещё вопрос",
        "body": "b",
        "options": [dict(item, label=item["label"][:1]) for item in OPTIONS],
        "refs": [url(20)],
    }


def answer_args(world: World) -> dict[str, Any]:
    return {"key": world.discussion, "question_no": world.question_no, "body": "Ответ"}


def conclusion_args(world: World) -> dict[str, Any]:
    return {
        "key": world.discussion,
        "decided": "Решено",
        "superseded": "ничего",
        "open": "ничего",
    }


def closing_discussion_args(world: World) -> dict[str, Any]:
    return {
        "key": world.closable_discussion,
        "decided": "Решено",
        "superseded": "ничего",
        "open": "ничего",
    }


CASES: list[Case] = [
    Case("add_entry", "title", wl.ENTRY_TITLE, with_field(entry_args, "title"), task_case),
    Case("add_entry", "body", wl.ENTRY_BODY, with_field(entry_args, "body"), task_case),
    Case("add_entry", "refs[0]", wl.REFERENCE, with_field(entry_args, "refs.0"), task_case),
    Case(
        "add_project_entry",
        "title",
        wl.ENTRY_TITLE,
        with_field(project_args, "title"),
        project_case,
    ),
    Case(
        "add_project_entry",
        "body",
        wl.ENTRY_BODY,
        with_field(project_args, "body"),
        project_case,
    ),
    Case(
        "add_project_entry",
        "refs[0]",
        wl.REFERENCE,
        with_field(project_args, "refs.0"),
        project_case,
    ),
    Case("add_summary", "done", wl.SUMMARY_DONE, with_field(summary_args, "done"), task_case),
    Case(
        "add_summary",
        "remaining",
        wl.SUMMARY_REMAINING,
        with_field(summary_args, "remaining"),
        task_case,
    ),
    Case(
        "add_summary",
        "blockers",
        wl.SUMMARY_BLOCKERS,
        with_field(summary_args, "blockers"),
        task_case,
    ),
    Case(
        "add_summary",
        "next_step",
        wl.SUMMARY_NEXT_STEP,
        with_field(summary_args, "next_step"),
        task_case,
    ),
    Case(
        "add_verdict",
        "evidence",
        wl.VERDICT_EVIDENCE,
        with_field(verdict_args, "evidence"),
        task_case,
    ),
    Case("resolve", "body", wl.ENTRY_BODY, with_field(resolve_args, "body"), task_case),
    Case(
        "close_task",
        "summary.done",
        wl.SUMMARY_DONE,
        with_field(close_args, "summary.done"),
        task_case,
    ),
    Case(
        "close_task",
        "summary.remaining",
        wl.SUMMARY_REMAINING,
        with_field(close_args, "summary.remaining"),
        task_case,
    ),
    Case(
        "close_task",
        "summary.blockers",
        wl.SUMMARY_BLOCKERS,
        with_field(close_args, "summary.blockers"),
        task_case,
    ),
    Case(
        "close_task",
        "summary.next_step",
        wl.SUMMARY_NEXT_STEP,
        with_field(close_args, "summary.next_step"),
        task_case,
    ),
    Case(
        "close_task",
        "summary.unmeasured",
        wl.SUMMARY_UNMEASURED,
        with_field(close_args, "summary.unmeasured"),
        task_case,
    ),
    Case(
        "close_task",
        "verdicts[0].evidence",
        wl.VERDICT_EVIDENCE,
        with_field(close_args, "verdicts.0.evidence"),
        task_case,
    ),
    Case(
        "close_task",
        "entries[0].title",
        wl.ENTRY_TITLE,
        with_field(close_args, "entries.0.title"),
        task_case,
    ),
    Case(
        "close_task",
        "entries[0].body",
        wl.ENTRY_BODY,
        with_field(close_args, "entries.0.body"),
        task_case,
    ),
    Case(
        "close_task",
        "entries[0].refs[0]",
        wl.REFERENCE,
        with_field(close_args, "entries.0.refs.0"),
        task_case,
    ),
    Case("ask", "title", wl.ENTRY_TITLE, with_field(ask_args, "title"), discussion_case),
    Case("ask", "body", wl.QUESTION_BODY, with_field(ask_args, "body"), discussion_case),
    Case(
        "ask",
        "options[0].label",
        wl.OPTION_LABEL,
        with_field(ask_args, "options.0.label"),
        discussion_case,
        char="L",
    ),
    Case(
        "ask",
        "options[0].text",
        wl.OPTION_TEXT,
        with_field(ask_args, "options.0.text"),
        discussion_case,
    ),
    Case("ask", "refs[0]", wl.REFERENCE, with_field(ask_args, "refs.0"), discussion_case),
    Case("answer", "body", wl.ENTRY_BODY, with_field(answer_args, "body"), discussion_case),
    Case(
        "answer",
        "choice",
        wl.CHOICE,
        with_field(answer_args, "choice"),
        discussion_case,
        char="C",
    ),
    Case(
        "add_conclusion",
        "decided",
        wl.CONCLUSION_DECIDED,
        with_field(conclusion_args, "decided"),
        discussion_case,
    ),
    Case(
        "add_conclusion",
        "superseded",
        wl.CONCLUSION_SUPERSEDED,
        with_field(conclusion_args, "superseded"),
        discussion_case,
    ),
    Case(
        "add_conclusion",
        "open",
        wl.CONCLUSION_OPEN,
        with_field(conclusion_args, "open"),
        discussion_case,
    ),
    Case(
        "close_discussion",
        "decided",
        wl.CONCLUSION_DECIDED,
        with_field(closing_discussion_args, "decided"),
        closable_case,
    ),
    Case(
        "close_discussion",
        "superseded",
        wl.CONCLUSION_SUPERSEDED,
        with_field(closing_discussion_args, "superseded"),
        closable_case,
    ),
    Case(
        "close_discussion",
        "open",
        wl.CONCLUSION_OPEN,
        with_field(closing_discussion_args, "open"),
        closable_case,
    ),
]


def lengths(limit: wl.TextLimit) -> list[tuple[str, int]]:
    """Длины проверки: у поля с зоной S, S+1, H, H+1; у точного предела — предел и предел+1."""
    if not limit.has_zone:
        return [("limit", limit.soft), ("over", limit.soft + 1)]
    return [
        ("S", limit.soft),
        ("S+1", limit.soft + 1),
        ("H", limit.hard),
        ("H+1", limit.hard + 1),
    ]


PARAMS = [
    pytest.param(case, label, length, id=f"{case.id}-{label}")
    for case in CASES
    for label, length in lengths(case.limit)
]


def strings(node: Any) -> list[str]:
    """Все строки значения, вглубь: так ищется, что текст лёг в запись знак в знак."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [text for value in node.values() for text in strings(value)]
    if isinstance(node, list):
        return [text for value in node for text in strings(value)]
    return []


async def stored(session: ClientSession, case: Case, world: World) -> list[dict[str, Any]]:
    reader, key = case.reader(world)
    page = await call(session, reader, key=key, limit=200)
    return page["items"]


@pytest.mark.parametrize(("case", "label", "length"), PARAMS)
async def test_every_field_obeys_its_limit(
    mcp_session: Connect, task_secret: str, world: World, case: Case, label: str, length: int
) -> None:
    """Контрольные длины: пометка в зоне, знак в знак, отказ выше H и дело без изменений."""
    text = case.text(length)
    arguments = case.build(world, text)
    async with mcp_session(task_secret) as session:
        before = await stored(session, case, world)
        if label in ("H+1", "over"):
            failure = await refuse(session, case.tool, **arguments)
            after = await stored(session, case, world)
            assert after == before
            assert "entry_fields_invalid" in failure
            assert f'"field": "{case.field}"' in failure
            assert '"reason": "too_long"' in failure
            assert f'"got": {length}' in failure
            assert f'"max": {case.limit.hard}' in failure
            assert f'"limit": {case.limit.soft}' in failure
            return
        response = await call(session, case.tool, **arguments)
        after = await stored(session, case, world)

    assert len(after) > len(before)
    assert any(text in strings(item) for item in after), (
        f"{case.id}: текст длины {length} не нашёлся в деле"
    )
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


async def test_cases_cover_exactly_the_fields_of_the_ten_tools() -> None:
    """Поле каждого из десяти инструментов названо в таблице случаев."""
    assert {case.tool for case in CASES} == {
        "add_entry",
        "add_project_entry",
        "add_summary",
        "add_verdict",
        "resolve",
        "close_task",
        "ask",
        "answer",
        "add_conclusion",
        "close_discussion",
    }


# --- Схема ----------------------------------------------------------------------------


def unwrap(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    """Узел схемы без `$ref` и без `anyOf` с `null`."""
    if "$ref" in node:
        return unwrap(defs[node["$ref"].split("/")[-1]], defs)
    if "anyOf" in node:
        options = [item for item in node["anyOf"] if item.get("type") != "null"]
        merged = {key: value for key, value in node.items() if key != "anyOf"}
        return {**unwrap(options[0], defs), **merged}
    return node


def field_node(schema: dict[str, Any], path: str) -> dict[str, Any]:
    defs = schema.get("$defs", {})
    node = unwrap({"properties": schema["properties"]}, defs)
    for part in path.split("."):
        name, bracket, _ = part.partition("[")
        node = unwrap(node["properties"][name], defs)
        if bracket:
            node = unwrap(node["items"], defs)
    return node


async def test_tools_list_names_the_limit_of_every_field(
    mcp_session: Connect, task_secret: str
) -> None:
    """У каждого поля `maxLength` равен S, число стоит в описании, а описание называет зону."""
    async with mcp_session(task_secret) as session:
        listed = {tool.name: tool for tool in (await session.list_tools()).tools}
    for case in CASES:
        node = field_node(listed[case.tool].input_schema, case.field)
        assert node["maxLength"] == case.limit.soft, case.id
        if case.field.endswith("refs[0]"):
            continue  # у элемента списка описания нет: число ссылок и длина — у списка
        assert f"up to {case.limit.soft} characters" in node["description"], case.id
        assert ("over_limit" in node["description"]) == case.limit.has_zone, case.id
    for name in ("add_entry", "add_project_entry", "ask"):
        refs = field_node(listed[name].input_schema, "refs")
        assert refs["maxItems"] == wl.MAX_REFERENCES
        assert "each up to 300 characters" in refs["description"]
        assert field_node(listed[name].input_schema, "refs[0]")["maxLength"] == 300


async def test_choice_and_relayed_from_are_exact_limits(
    mcp_session: Connect, task_secret: str, world: World
) -> None:
    """`relayed_from` длиннее 64 отказывает `too_long`, ровно 64 доходит до домена."""
    async with mcp_session(task_secret) as session:
        listed = {tool.name: tool for tool in (await session.list_tools()).tools}
        props = listed["answer"].input_schema["properties"]
        too_long = await refuse(
            session,
            "answer",
            key=world.discussion,
            question_no=world.question_no,
            relayed_from="a" * 65,
        )
        at_limit = await refuse(
            session,
            "answer",
            key=world.discussion,
            question_no=world.question_no,
            relayed_from="a" * 64,
        )
    assert unwrap(props["relayed_from"], {})["maxLength"] == 64
    assert '"reason": "too_long"' in too_long
    assert '"limit": 64' in too_long
    assert "too_long" not in at_limit


async def test_references_are_counted_exactly(
    mcp_session: Connect, task_secret: str, world: World
) -> None:
    """Пятьдесят ссылок принимаются, пятьдесят одна — `too_many`."""
    async with mcp_session(task_secret) as session:
        accepted = await call(
            session,
            "add_entry",
            key=world.task,
            type="note",
            title="t",
            refs=[url(20 + i) for i in range(50)],
        )
        refused = await refuse(
            session,
            "add_entry",
            key=world.task,
            type="note",
            title="t",
            refs=[url(20 + i) for i in range(51)],
        )
    assert "over_limit" not in accepted
    assert '"reason": "too_many"' in refused
    assert '"max": 50' in refused


async def test_ask_about_a_task_opens_nothing_when_refused(
    mcp_session: Connect, task_secret: str, world: World
) -> None:
    """Отказ `ask` по ключу задачи не заводит обсуждение."""
    async with mcp_session(task_secret) as session:
        before = await call(session, "list_discussions", project="TRK")
        failure = await refuse(
            session,
            "ask",
            key=world.task,
            addressees=["owner"],
            title="ж" * (wl.ENTRY_TITLE.hard + 1),
        )
        after = await call(session, "list_discussions", project="TRK")
    assert '"reason": "too_long"' in failure
    assert after == before


async def test_several_fields_over_the_limit_are_refused_together(
    mcp_session: Connect, task_secret: str, world: World
) -> None:
    """Отказ называет все поля сразу, пометки в зоне при отказе не возвращаются."""
    async with mcp_session(task_secret) as session:
        failure = await refuse(
            session,
            "add_summary",
            key=world.task,
            done="д" * (wl.SUMMARY_DONE.hard + 1),
            remaining="я" * (wl.SUMMARY_REMAINING.hard + 5),
            blockers="ы" * (wl.SUMMARY_BLOCKERS.soft + 1),
            next_step="н",
        )
    assert '"field": "done"' in failure
    assert '"field": "remaining"' in failure
    assert '"field": "blockers"' not in failure


async def test_several_marks_come_back_in_one_response(
    mcp_session: Connect, task_secret: str, world: World
) -> None:
    """Несколько полей в зоне — список `over_limit` из нескольких пометок, по порядку."""
    async with mcp_session(task_secret) as session:
        response = await call(
            session,
            "add_summary",
            key=world.task,
            done="д" * (wl.SUMMARY_DONE.soft + 3),
            remaining="я",
            blockers="ы" * (wl.SUMMARY_BLOCKERS.soft + 1),
            next_step="н",
        )
    assert [(item["field"], item["over"]) for item in response["over_limit"]] == [
        ("done", 3),
        ("blockers", 1),
    ]


async def test_rest_still_takes_a_long_entry_body(
    auth_client: AsyncClient, project: Project, world: World
) -> None:
    """Пределы человека прежние: тело 7 000 знаков через REST принимается."""
    del project
    filed = await auth_client.post(
        f"/api/v1/tasks/{world.task}/entries",
        json={"type": "note", "title": "Длинная заметка человека", "body": "ж" * 7_000},
    )
    assert filed.status_code in (200, 201), filed.text


def test_hard_limit_is_a_tenth_above_the_visible_one() -> None:
    """H = ⌊1,1·S⌋ у всех полей с зоной; у заголовка H — колонка хранения."""
    assert wl.hard_limit(232) == wl.ENTRY_TITLE.hard == 255
    for case in CASES:
        limit = case.limit
        if limit.has_zone:
            assert limit.hard == limit.soft * 11 // 10, case.id
        else:
            assert limit.hard == limit.soft, case.id
    assert [wl.hard_limit(s) for s in (6_000, 3_500, 250, 2_000, 1_000, 500, 600, 1_500)] == [
        6_600,
        3_850,
        275,
        2_200,
        1_100,
        550,
        660,
        1_650,
    ]
