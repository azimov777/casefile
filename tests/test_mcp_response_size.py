"""Предел ответа инструмента MCP — 35 000 знаков, и его стережёт этот файл (TRK-805, TRK-804).

Каждый инструмент из `tools/list` вызывается на крупных данных с наибольшими допустимыми
аргументами, и ответ не должен быть длиннее `RESPONSE_LIMIT`. Способ счёта — решение о
пределе (`app/mcp/response_size.py`): наибольший из блоков ответа, единицы UTF-16, картинка
`read_file` не считается.

Три вещи держат файл честным:

- **Инструмент без случая роняет набор.** Имена случаев сверяются с `tools/list` сервера
  (из реестра, а не списком руками): новый инструмент появляется здесь сам и без своего
  случая падает, называя себя.
- **Предел не ослабляется.** Инструмент, который сегодня за пределом, стоит в `OVER_LIMIT`
  с ключом задачи, которая его правит, и идёт строгим `xfail`: когда её правка уложила ответ
  в предел, `xpass` валит набор, пока запись не снята.
- **Случай проверяет сам себя.** Вызов, который должен удаться, и впрямь удаётся, а отказ —
  отказывает: короткий ответ «ошибка аргументов» не должен сойти за ответ в пределе.

Данные строятся один раз на файл: первый же прогнанный случай собирает фикстуру и замеряет
все случаи, остальные читают замер. Отдельная фикстура на случай стоила бы минут.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, InputRequiredResult, TextContent
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.project import Project
from app.domain.area_links import MAX_AREA_LINK_REASON_LENGTH
from app.domain.areas import MAX_AREA_DESCRIPTION_LENGTH
from app.domain.authors import Author, AuthorKind
from app.domain.case import HEADING_PAGE_LIMIT
from app.domain.write_limits import (
    CONCLUSION_DECIDED,
    ENTRY_BODY,
    OPTION_TEXT,
    PARTICIPANT_DESCRIPTION,
    QUESTION_BODY,
    REASON,
    SUMMARY_BLOCKERS,
    SUMMARY_DONE,
    SUMMARY_NEXT_STEP,
    SUMMARY_REMAINING,
    SUMMARY_UNMEASURED,
    TASK_CHECK,
    TASK_CONSTRAINTS,
    TASK_CONTEXT,
    TASK_DESCRIPTION,
    TASK_GOAL,
    TASK_OUTPUT,
    VERDICT_EVIDENCE,
    TextLimit,
)
from app.mcp.response_size import RESPONSE_LIMIT, response_length
from app.mcp.skills import SKILLS_DIR
from app.mcp.tools.discussions.list_discussions import MAX_DISCUSSIONS_PAGE
from app.mcp.tools.files.list_files import MAX_FILES_PAGE
from app.mcp.tools.links.list_see_also import MAX_SEE_ALSO_PAGE
from app.mcp.tools.registries.list_areas import MAX_AREAS_PAGE
from app.services import areas as areas_service
from app.services import files as files_service
from app.services import installation_settings as settings_service
from app.services import projects as projects_service
from app.services.auth import Actor
from conftest import Connect, call, tool_text
from mcp import ClientSession

OWNER = Author(kind=AuthorKind.HUMAN, signature="owner")

#: Ключи задач программы TRK-804, которым можно отдать инструмент за пределом.
CHILD_TASKS = frozenset({"TRK-806", "TRK-807", "TRK-808", "TRK-809", "TRK-810"})

#: Инструменты и отказы, ответ которых на фикстуре сегодня длиннее предела: имя случая →
#: ключ задачи, которая его правит. Запись снимает та же задача, когда правка уложила
#: ответ в предел (строгий `xfail` иначе падает как `xpass`).
OVER_LIMIT: dict[str, str] = {}


#: Крупная строка: кириллица, чтобы длина в знаках и в байтах различались.
def big(size: int, word: str = "данные ") -> str:
    return (word * (size // len(word) + 1))[:size]


# --- Фикстура крупных данных ----------------------------------------------------------

DECISIONS = 300
ATTRIBUTES = 50
AREAS = 66  # больше наибольшей страницы `list_areas` (46) и числа связей страницы (64)


def area_key(number: int) -> str:
    """Ключ области наибольшей длины (`MAX_AREA_KEY_LENGTH`, 32): адрес идёт в каждой строке."""
    return f"area-{number:02d}-".ljust(32, "x")


BULK_TASKS = 250
ENTRIES = 300
CASE_ENTRIES = 100
CASE_AREA = "spare"
CHILDREN = 100
LINKS = 100
DISCUSSIONS = 250
FILES = 250
CHECKS = 4  # сумма длин проверок ограничена (TASK_CHECKS_TOTAL), объём даёт число элементов


def body_of(number: int) -> int:
    """Длина тела номера `number`: каждое десятое — предельное (65 536), остальные короче.

    Все записи по 65 536 знаков дали бы ответ в десятки мегабайт, и клиент теста вместе с
    сервером съедал бы память виртуальной машины Docker (процесс убивался по OOM). Предела
    это не прячет: страницы остаются в сотни раз длиннее 35 000, а каждое предельное
    значение само длиннее предела.
    """
    return ENTRY_BODY.hard if number % 10 == 0 else 4_000


@dataclass
class World:
    """Что заведено: ключи, нужные случаям."""

    session: ClientSession
    big_task: str = "TRK-1"
    bulk: list[str] = field(default_factory=list)
    spare: dict[str, str] = field(default_factory=dict)
    file_ids: list[str] = field(default_factory=list)
    decision_nos: list[int] = field(default_factory=list)
    discussion: str = ""


def sections(full: bool, checks: int = 1) -> dict[str, Any]:
    """Разделы задачи: короткие или каждый на предельной длине H (`write_limits`)."""

    def text(limit: TextLimit) -> str:
        return big(limit.hard if full else 80)

    return {
        "goal": text(TASK_GOAL),
        "context": text(TASK_CONTEXT),
        "constraints": text(TASK_CONSTRAINTS),
        "output": text(TASK_OUTPUT),
        "checks": [big(TASK_CHECK.hard if full else 80, "проверка ") for _ in range(checks)],
    }


async def new_task(
    world: World,
    title: str,
    *,
    full: bool = False,
    checks: int = 1,
    parent: str | None = None,
) -> str:
    arguments: dict[str, Any] = {
        "project": "TRK",
        "title": title,
        "description": big(TASK_DESCRIPTION.hard if full else 80),
        "sections": sections(full, checks),
        "area": "TRK/core",
        "assignee": "owner",
    }
    if parent is not None:
        arguments["parent"] = parent
    created = await call(world.session, "create_task", **arguments)
    return str(created["key"])


async def into_work(world: World, key: str) -> None:
    await call(world.session, "transition", key=key, to="open")
    await call(world.session, "transition", key=key, to="in_progress")


async def prepare(db_session: AsyncSession, actor: Actor) -> list[str]:
    """Данные, которые идут мимо MCP, — до подключения клиента.

    Сессия теста одна, и сервер делит её с тестом под замком (`mcp_sessions`): запись в неё
    напрямую при открытом клиенте идёт параллельно проверке токена и рвёт соединение.
    """
    for name, value in (("mcp_page_size", "200"), ("mcp_text_limit", "100000")):
        await settings_service.set_setting(db_session, OWNER, name, value)
    for number in range(AREAS):
        await areas_service.create_area(
            db_session,
            actor=actor,
            address=f"TRK/{area_key(number)}",
            title=big(255, f"Область {number} "),
            description=big(MAX_AREA_DESCRIPTION_LENGTH),
        )
    await areas_service.create_area(db_session, actor=actor, address="TRK/spare", title="Запас")
    file_ids: list[str] = []
    for number in range(FILES):
        card = await files_service.upload_file(
            db_session,
            actor=actor,
            project="TRK",
            name=f"{number:03d}-{big(240, 'файл')}.txt",
            data=f"содержимое {number}".encode(),
            mime_type="text/plain",
        )
        file_ids.append(str(card.id))

    await projects_service.create_project(
        db_session, actor=actor, key="OTH", title="Другой проект", description=""
    )
    await areas_service.create_area(db_session, actor=actor, address="OTH/core", title="Ядро")
    await db_session.commit()
    return file_ids


async def build(session: ClientSession, world: World) -> None:
    """Крупные данные через MCP: решения, атрибуты, большая задача, россыпь."""

    for number in range(ATTRIBUTES):
        await call(
            session,
            "set_attribute",
            key="TRK",
            name=f"attribute-{number:02d}",
            value=big(1_000),
        )
    for number in range(DECISIONS):
        added = await call(
            session,
            "add_project_entry",
            key="TRK",
            type="decision",
            title=big(255, f"Решение {number} "),
            body=big(body_of(number)),
        )
        world.decision_nos.append(int(added["no"]))

    # Большая задача: все разделы по предельной длине, сто проверок, дело в сотни записей.
    big_task = await new_task(world, big(255, "Большая задача "), full=True, checks=CHECKS)
    assert big_task == world.big_task, big_task
    await into_work(world, big_task)
    await call(
        session,
        "update_task",
        key=big_task,
        changes={"decisions": [f"TRK#{no}" for no in world.decision_nos[:20]]},
    )
    for number in range(ENTRIES):
        await call(
            session,
            "add_entry",
            key=big_task,
            type="note",
            title=big(255, f"Запись {number} "),
            body=big(body_of(number)),
        )
    part = big(SUMMARY_DONE.hard)
    await call(
        session,
        "add_summary",
        key=big_task,
        done=part,
        remaining=big(SUMMARY_REMAINING.hard),
        blockers=big(SUMMARY_BLOCKERS.hard),
        next_step=big(SUMMARY_NEXT_STEP.hard),
    )
    for number in range(CHILDREN):
        await new_task(world, f"Ребёнок {number}", parent=big_task)
    for number in range(BULK_TASKS):
        world.bulk.append(
            await new_task(
                world,
                big(255, f"Задача {number} "),
                full=number % 10 == 0,
            )
        )
    for other in world.bulk[:LINKS]:
        await call(session, "link", key=big_task, kind="relates", other=other)
    # Связи области: из первой во все остальные, причина на пределе; последняя область — в архив.
    source = f"TRK/{area_key(0)}"
    for target in [f"TRK/{area_key(n)}" for n in range(1, AREAS)] + ["TRK/spare"]:
        await call(
            session,
            "link",
            key=source,
            kind="see_also",
            other=target,
            reason=big(MAX_AREA_LINK_REASON_LENGTH),
        )
    await call(
        session,
        "archive_project",
        key=f"TRK/{area_key(AREAS - 1)}",
        reason="Архив для замера",
    )
    for number in range(DISCUSSIONS):
        asked = await call(
            session,
            "ask",
            key=big_task,
            addressees=["owner"],
            title=big(255, f"Вопрос {number} "),
            body=big(2_000),
        )
        if number == 0:
            world.discussion = str(asked["discussion"])
    # Дела области и обсуждения в сотню записей: `get_area_case` и `get_discussion_case`.
    for number in range(CASE_ENTRIES):
        for owner in (f"TRK/{CASE_AREA}", world.discussion):
            await call(
                session,
                "add_project_entry",
                key=owner,
                type="note",
                title=big(255, f"Запись {number} "),
                body=big(body_of(number)),
            )
    # Задачи под случаи изменяющих инструментов: у каждой своя роль, чтобы случаи не мешали.
    world.spare["transition"] = await new_task(world, "Для transition")
    world.spare["update"] = await new_task(world, "Для update_task")
    world.spare["move"] = await new_task(world, "Для move_task")
    world.spare["close"] = await new_task(world, "Для close_task")
    await into_work(world, world.spare["close"])
    world.spare["verdict"] = await new_task(world, "Для add_verdict")
    await into_work(world, world.spare["verdict"])
    world.spare["remark"] = await new_task(world, "Для resolve")
    await into_work(world, world.spare["remark"])


# --- Случаи ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    """Один вызов: имя инструмента, ждёт ли он отказа, как вызывается."""

    tool: str
    refused: bool
    run: Callable[[World], Awaitable[CallToolResult]]


CASES: dict[str, Case] = {}


def case(
    name: str, *, tool: str | None = None, refused: bool = False
) -> Callable[[Callable[[World], Awaitable[CallToolResult]]], Callable[..., Any]]:
    """Заводит случай; имя без `tool` — само имя инструмента."""

    def register(run: Callable[[World], Awaitable[CallToolResult]]) -> Callable[..., Any]:
        assert name not in CASES, name
        CASES[name] = Case(tool or name, refused, run)
        return run

    return register


async def raw(world: World, tool: str, **arguments: Any) -> CallToolResult:
    return await world.session.call_tool(tool, arguments)


def simple(name: str, **arguments: Any) -> None:
    """Случай из одного вызова с готовыми аргументами."""

    tool = name.removesuffix("_last")  # второй случай того же инструмента — с суффиксом `_last`

    async def run(world: World) -> CallToolResult:
        return await raw(world, tool, **arguments)

    CASES[name] = Case(tool, False, run)


# Чтение: наибольшие допустимые аргументы.
simple("get_project", key="TRK", include_archived_areas=True)
simple("list_attributes", key="TRK", limit=200)
simple("list_projects", include_archived=True, limit=200)
simple("list_participants", limit=200)
simple("search_tasks", project=["TRK"], fields=[], limit=200)
simple("read_entries", key="TRK-1", limit=200)
simple("get_task_case", key="TRK-1", limit=200)
simple("get_task_case_last", key="TRK-1", last=200, since="2020-01-01T00:00:00Z")
simple("get_project_case", key="TRK", limit=200)
simple("get_project_case_last", key="TRK", last=200, since="2020-01-01T00:00:00Z")
simple("get_area_case", key=f"TRK/{CASE_AREA}", limit=200)
simple("get_area_case_last", key=f"TRK/{CASE_AREA}", last=200, since="2020-01-01T00:00:00Z")
simple("read_project_entries", key="TRK", limit=200)
simple("wait_journal", project="TRK", after=0, limit=200, timeout=0)
simple("list_discussions", project="TRK", limit=MAX_DISCUSSIONS_PAGE)
simple("list_files", project="TRK", limit=MAX_FILES_PAGE)
simple("list_task_links", key="TRK-1", limit=97)
simple("list_areas", key="TRK", include_archived=True, limit=MAX_AREAS_PAGE)
simple("list_see_also", key=f"TRK/{area_key(0)}", limit=MAX_SEE_ALSO_PAGE)
simple("list_task_decisions", key="TRK-1")
simple("list_skills")
simple("list_task_entries", key="TRK-1", limit=HEADING_PAGE_LIMIT)
simple("list_project_entries", key="TRK", limit=HEADING_PAGE_LIMIT)


def _skill_case(skill: str) -> None:
    """Скил каталога: каждый целиком в пределе по кускам; случай на имя папки `skills/`."""

    async def run(world: World) -> CallToolResult:
        return await raw(world, "get_skill", name=skill)

    CASES[f"get_skill:{skill}"] = Case("get_skill", False, run)


for _skill in sorted(path.parent.name for path in SKILLS_DIR.glob("*/SKILL.md")):
    _skill_case(_skill)


@case("get_task")
async def _get_task(world: World) -> CallToolResult:
    return await raw(world, "get_task", key=world.big_task)


@case("get_task_brief")
async def _get_task_brief(world: World) -> CallToolResult:
    return await raw(world, "get_task_brief", key=world.big_task)


@case("get_discussion_case")
async def _get_discussion_case(world: World) -> CallToolResult:
    return await raw(world, "get_discussion_case", key=world.discussion, limit=200)


@case("get_discussion_case_last", tool="get_discussion_case")
async def _get_discussion_case_last(world: World) -> CallToolResult:
    return await raw(
        world, "get_discussion_case", key=world.discussion, last=200, since="2020-01-01T00:00:00Z"
    )


@case("read_file")
async def _read_file(world: World) -> CallToolResult:
    return await raw(world, "read_file", file=world.file_ids[0])


# Подшивающие: самые длинные допустимые значения.


@case("add_entry")
async def _add_entry(world: World) -> CallToolResult:
    return await raw(
        world,
        "add_entry",
        key=world.big_task,
        type="finding",
        title=big(255),
        body=big(ENTRY_BODY.hard),
        refs=[f"TRK#{no}" for no in world.decision_nos[:50]],
    )


@case("add_project_entry")
async def _add_project_entry(world: World) -> CallToolResult:
    return await raw(
        world,
        "add_project_entry",
        key="TRK",
        type="finding",
        title=big(255),
        body=big(ENTRY_BODY.hard),
    )


@case("add_summary")
async def _add_summary(world: World) -> CallToolResult:
    part = big(SUMMARY_DONE.hard)
    return await raw(
        world,
        "add_summary",
        key=world.big_task,
        done=part,
        remaining=big(SUMMARY_REMAINING.hard),
        blockers=big(SUMMARY_BLOCKERS.hard),
        next_step=big(SUMMARY_NEXT_STEP.hard),
    )


@case("add_verdict")
async def _add_verdict(world: World) -> CallToolResult:
    return await raw(
        world,
        "add_verdict",
        key=world.spare["verdict"],
        check_no=1,
        outcome="passed",
        evidence=big(VERDICT_EVIDENCE.hard),
    )


@case("ask")
async def _ask(world: World) -> CallToolResult:
    result = await raw(
        world,
        "ask",
        key=world.spare["verdict"],
        addressees=["owner"],
        title=big(255),
        body=big(QUESTION_BODY.hard),
        options=[{"label": f"вариант {n}", "text": big(OPTION_TEXT.hard)} for n in range(8)],
        refs=[f"TRK#{no}" for no in world.decision_nos[:50]],
    )
    if not result.is_error and result.structured_content is not None:
        world.spare["discussion"] = str(result.structured_content["discussion"])
        world.spare["question_no"] = str(result.structured_content["no"])
    return result


@case("answer")
async def _answer(world: World) -> CallToolResult:
    return await raw(
        world,
        "answer",
        key=world.spare["discussion"],
        question_no=int(world.spare["question_no"]),
        body=big(ENTRY_BODY.hard),
    )


@case("resolve")
async def _resolve(world: World) -> CallToolResult:
    remark = await call(
        world.session,
        "add_entry",
        key=world.spare["remark"],
        type="remark",
        title="Замечание",
        body="Wrong",
    )
    return await raw(
        world,
        "resolve",
        key=world.spare["remark"],
        remark_no=int(remark["no"]),
        outcome="fixed",
        body=big(ENTRY_BODY.hard),
    )


@case("add_conclusion")
async def _add_conclusion(world: World) -> CallToolResult:
    return await raw(
        world,
        "add_conclusion",
        key=world.spare["discussion"],
        decided=big(200) + "\n" + big(CONCLUSION_DECIDED.hard - 201),
        superseded="nothing",
        open="nothing",
    )


@case("close_discussion")
async def _close_discussion(world: World) -> CallToolResult:
    asked = await call(
        world.session,
        "ask",
        key=world.spare["verdict"],
        addressees=["owner"],
        title="Закрыть",
    )
    await call(world.session, "answer", key=asked["discussion"], question_no=int(asked["no"]))
    return await raw(
        world,
        "close_discussion",
        key=asked["discussion"],
        decided=big(200) + "\n" + big(CONCLUSION_DECIDED.hard - 201),
        superseded="nothing",
        open="nothing",
    )


@case("create_task")
async def _create_task(world: World) -> CallToolResult:
    return await raw(
        world,
        "create_task",
        project="TRK",
        title=big(255),
        description=big(TASK_DESCRIPTION.hard),
        sections=sections(True, checks=CHECKS),
        area="TRK/core",
        decisions=[f"TRK#{no}" for no in world.decision_nos[:20]],
    )


@case("update_task")
async def _update_task(world: World) -> CallToolResult:
    return await raw(
        world,
        "update_task",
        key=world.spare["update"],
        changes={"description": big(TASK_DESCRIPTION.hard), "goal": big(TASK_GOAL.hard)},
    )


@case("transition")
async def _transition(world: World) -> CallToolResult:
    return await raw(world, "transition", key=world.spare["transition"], to="open")


@case("close_task")
async def _close_task(world: World) -> CallToolResult:
    part = big(SUMMARY_DONE.hard)
    return await raw(
        world,
        "close_task",
        key=world.spare["close"],
        summary={
            "done": part,
            "remaining": "nothing",
            "blockers": "nothing",
            "next_step": "no steps",
            "unmeasured": big(SUMMARY_UNMEASURED.hard),
        },
        verdicts=[{"check_no": 1, "outcome": "passed", "evidence": big(VERDICT_EVIDENCE.hard)}],
        entries=[
            {"type": "artifact", "title": big(255), "body": big(ENTRY_BODY.hard)} for _ in range(5)
        ],
    )


@case("move_task")
async def _move_task(world: World) -> CallToolResult:
    return await raw(
        world,
        "move_task",
        key=world.spare["move"],
        project="OTH",
        area="OTH/core",
        reason=big(REASON.hard),
    )


@case("link")
async def _link(world: World) -> CallToolResult:
    return await raw(
        world,
        "link",
        key=world.big_task,
        kind="relates",
        other=world.bulk[-1],
    )


@case("unlink")
async def _unlink(world: World) -> CallToolResult:
    return await raw(world, "unlink", key=world.big_task, kind="relates", other=world.bulk[-1])


@case("create_project")
async def _create_project(world: World) -> CallToolResult:
    return await raw(
        world, "create_project", key="BIGPROJECT", title=big(255), description=big(320)
    )


@case("update_project")
async def _update_project(world: World) -> CallToolResult:
    return await raw(world, "update_project", key="OTH", title=big(255), description=big(320))


@case("archive_project")
async def _archive_project(world: World) -> CallToolResult:
    return await raw(world, "archive_project", key="OTH", reason=big(REASON.hard))


@case("restore_project")
async def _restore_project(world: World) -> CallToolResult:
    return await raw(world, "restore_project", key="OTH", reason=big(REASON.hard))


@case("set_attribute")
async def _set_attribute(world: World) -> CallToolResult:
    return await raw(
        world,
        "set_attribute",
        key="TRK",
        name="attribute-00",
        value=big(1_000),
        reason=big(REASON.hard),
    )


@case("remove_attribute")
async def _remove_attribute(world: World) -> CallToolResult:
    return await raw(
        world, "remove_attribute", key="TRK", name="attribute-01", reason=big(REASON.hard)
    )


@case("register_participant")
async def _register_participant(world: World) -> CallToolResult:
    return await raw(
        world,
        "register_participant",
        kind="agent",
        name="BigAgent",
        description=big(PARTICIPANT_DESCRIPTION.hard),
    )


@case("update_participant")
async def _update_participant(world: World) -> CallToolResult:
    return await raw(
        world, "update_participant", name="BigAgent", description=big(PARTICIPANT_DESCRIPTION.hard)
    )


@case("request_file_upload")
async def _request_file_upload(world: World) -> CallToolResult:
    return await raw(
        world,
        "request_file_upload",
        project="TRK",
        name=big(251, "имя") + ".txt",
        mime_type="text/plain",
    )


@case("request_file_replace")
async def _request_file_replace(world: World) -> CallToolResult:
    return await raw(world, "request_file_replace", file=world.file_ids[1])


@case("delete_file")
async def _delete_file(world: World) -> CallToolResult:
    return await raw(world, "delete_file", file=world.file_ids[2])


@case("delete_files")
async def _delete_files(world: World) -> CallToolResult:
    # Одного файла уже нет: его стёр `delete_file`.
    live = len(world.file_ids) - 1
    return await raw(world, "delete_files", expected_count=live, project="TRK")


# Отказы с самыми длинными `details` на крупных данных.

CLOSING = {
    "done": "Закрыта",
    "remaining": "nothing",
    "blockers": "nothing",
    "next_step": "no steps",
    "unmeasured": "nothing",
}


@case("refusal:area_required", tool="create_task", refused=True)
async def _area_required(world: World) -> CallToolResult:
    return await raw(
        world,
        "create_task",
        project="TRK",
        title="Без области",
        description="Область не названа",
        sections=sections(False),
    )


@case("refusal:checks_not_passed", tool="close_task", refused=True)
async def _checks_not_passed(world: World) -> CallToolResult:
    return await raw(world, "close_task", key=world.big_task, summary=CLOSING)


@case("refusal:task_has_open_discussions", tool="close_task", refused=True)
async def _open_discussions(world: World) -> CallToolResult:
    # Все сто проверок пройдены, и закрытию мешают только прикреплённые обсуждения.
    verdicts = [
        {"check_no": number, "outcome": "passed", "evidence": "Проверено"}
        for number in range(1, CHECKS + 1)
    ]
    return await raw(world, "close_task", key=world.big_task, summary=CLOSING, verdicts=verdicts)


@case("refusal:task_has_unclosed_children", tool="transition", refused=True)
async def _unclosed_children(world: World) -> CallToolResult:
    return await raw(world, "transition", key=world.big_task, to="cancelled", reason="Отмена")


@case("refusal:extra_forbidden", tool="create_task", refused=True)
async def _extra_forbidden(world: World) -> CallToolResult:
    return await raw(
        world,
        "create_task",
        project="TRK",
        title="Лишнее",
        description="Лишний аргумент",
        goal="верхним уровнем вместо sections",
    )


# --- Замер ----------------------------------------------------------------------------

#: Замер всех случаев: имя → (длина ответа, отказ ли, начало текста). Строится один раз.
MEASURED: dict[str, tuple[int, bool, str]] = {}


type Measure = Callable[[], Awaitable[dict[str, tuple[int, bool, str]]]]


@pytest.fixture
def measure(
    mcp_server: MCPServer,
    db_session: AsyncSession,
    main_actor: Actor,
    main_secret: str,
    project: Project,
    mcp_session: Connect,
) -> Measure:
    """Замер каждого случая на крупных данных; собирается первым же вызовом.

    Фикстура отдаёт функцию, а не готовый замер: клиент MCP держит группу задач, и открыть
    его в фикстуре, а использовать в другой задаче теста — значит закрыть соединение под
    вызовом.
    """

    async def run() -> dict[str, tuple[int, bool, str]]:
        if MEASURED:
            return MEASURED
        # Длину берём на сервере, а не из того, что дошло до клиента: ответ в сотни тысяч знаков
        # клиент теста обрывает («SSE stream ended»), и именно такие ответы здесь и ищут.
        answered: dict[str, CallToolResult] = {}
        original = mcp_server.call_tool

        async def spy(
            name: str, arguments: dict[str, Any], context: Any = None
        ) -> CallToolResult | InputRequiredResult:
            try:
                result = await original(name, arguments, context)
            except Exception as error:
                # Отказ разбора аргументов SDK превращает в ответ-ошибку уже выше, как здесь.
                answered[name] = CallToolResult(
                    content=[TextContent(type="text", text=str(error))], is_error=True
                )
                raise
            if isinstance(result, CallToolResult):
                answered[name] = result
            return result

        mcp_server.call_tool = spy  # type: ignore[method-assign]
        file_ids = await prepare(db_session, main_actor)
        async with mcp_session(main_secret) as session:
            world = World(session=session, file_ids=file_ids)
            await build(session, world)
            for name, item in CASES.items():
                answered.clear()
                try:
                    await item.run(world)
                except Exception as error:
                    if item.tool not in answered:
                        MEASURED[name] = (0, item.refused, f"вызов оборвался: {error!r}")
                        continue
                if item.tool not in answered:
                    MEASURED[name] = (0, item.refused, "инструмент не ответил")
                    continue
                result = answered[item.tool]
                MEASURED[name] = (response_length(result), result.is_error, tool_text(result)[:300])
        for name, (size, errored, head) in MEASURED.items():
            print(f"MEASURE\t{name}\t{size}\t{'отказ' if errored else 'успех'}\t{head[:160]!r}")
        return MEASURED

    return run


def params() -> list[Any]:
    return [
        pytest.param(
            name,
            marks=[pytest.mark.xfail(strict=True, reason=OVER_LIMIT[name])]
            if name in OVER_LIMIT
            else [],
            id=name,
        )
        for name in CASES
    ]


# --- Проверки -------------------------------------------------------------------------


async def test_every_registered_tool_has_a_case(mcp_session: Connect, main_secret: str) -> None:
    """Множество инструментов `tools/list` равно множеству инструментов случаев."""
    async with mcp_session(main_secret) as session:
        listed = {tool.name for tool in (await session.list_tools()).tools}
    covered = {item.tool for item in CASES.values()}
    assert listed - covered == set(), (
        f"tools without a case in tests/test_mcp_response_size.py: {sorted(listed - covered)}"
    )
    assert covered - listed == set(), (
        f"cases name tools missing from tools/list: {sorted(covered - listed)}"
    )


def test_the_over_limit_table_names_cases_and_child_tasks() -> None:
    """В `OVER_LIMIT` — существующие случаи и ключи детей программы, ничего лишнего."""
    assert set(OVER_LIMIT) <= set(CASES), sorted(set(OVER_LIMIT) - set(CASES))
    assert set(OVER_LIMIT.values()) <= CHILD_TASKS, OVER_LIMIT


@pytest.mark.parametrize("name", params())
async def test_a_tool_answers_within_the_limit(name: str, measure: Measure) -> None:
    """Ответ на крупных данных не длиннее `RESPONSE_LIMIT` знаков."""
    measured = await measure()
    length, errored, head = measured[name]
    item = CASES[name]
    assert not head.startswith("вызов оборвался"), f"{name}: {head}"
    assert errored == item.refused, (
        f"{name}: the case must {'be refused' if item.refused else 'succeed'}, "
        f"it {'was refused' if errored else 'succeeded'}: {head}"
    )
    assert length <= RESPONSE_LIMIT, (
        f"{item.tool} ({name}): the answer is {length} characters, the limit is {RESPONSE_LIMIT}"
    )


def test_the_text_block_is_the_compact_structured_content() -> None:
    """Текстовый блок — тот же компактный JSON, что `structuredContent` (TRK~39#7)."""
    from app.mcp.response_size import with_compact_text

    structured = {"items": [{"title": "Дело", "no": 1}], "next_cursor": None}
    sdk = CallToolResult(
        content=[TextContent(type="text", text=json.dumps(structured, indent=2))],
        structured_content=structured,
    )
    fixed = with_compact_text(sdk)
    block = fixed.content[0]
    assert isinstance(block, TextContent)
    assert block.text == '{"items":[{"title":"Дело","no":1}],"next_cursor":null}'
    assert response_length(fixed) == len(block.text)


def test_the_length_counts_utf16_units_and_skips_images() -> None:
    """Знак вне BMP — две единицы, как у клиента; картинка в длину не входит."""
    from mcp_types import ImageContent

    result = CallToolResult(
        content=[
            TextContent(type="text", text="a😀"),
            ImageContent(type="image", data="A" * 100_000, mime_type="image/png"),
        ],
    )
    assert response_length(result) == 3


def test_a_page_fits_its_budget_and_always_moves() -> None:
    """Страница набирается до бюджета; одна строка длиннее бюджета всё же отдаётся."""
    from app.mcp.response_size import clip, fit_within

    assert fit_within([10, 10, 10], lambda size: size, budget=25) == 2
    assert fit_within([10, 10], lambda size: size, budget=25) == 2
    assert fit_within([50, 10], lambda size: size, budget=25) == 1
    assert fit_within([], lambda size: size, budget=25) == 0
    assert clip("abcdef", 3) == ("abc", True)
    assert clip("abc", 3) == ("abc", False)
