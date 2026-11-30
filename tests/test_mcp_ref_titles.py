"""Ссылки записей дела в ответах MCP несут название цели (TRK-868).

Проверяется то, ради чего ссылка стала `{ref, title}`: название берётся у каждого вида цели,
URL и закрытая агенту цель остаются без него, длинное название обрезано и называет полную
длину, а длина страницы со ссылками на пределе известна измерением, а не таблицей.
"""

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.participant import Participant
from app.db.models.project import Project
from app.db.models.task import Task
from app.db.repositories.participant_projects import ParticipantProjectRepository
from app.domain.case import MAX_REFS, REF_TITLE_LIMIT
from app.domain.participants import PARTICIPANT_NAME_MAX, ParticipantKind
from app.domain.project_access import ProjectAccessMode
from app.domain.tokens import TokenKind
from app.mcp.tools.case.views import EntryView, RefView, ref_view
from app.mcp.views import AuthorView, PageView
from app.services import participants as participants_service
from app.services import projects as projects_service
from app.services import tasks as tasks_service
from app.services import tokens as tokens_service
from app.services.auth import TRACKER_ACTOR, Actor
from conftest import Connect, call, make_task

#: Допуск окна для длины страницы (TRK/mcp#88).
WINDOW = 35_000


def compact_length(value: Any) -> int:
    """Длина компактного JSON `structuredContent`: способ счёта TRK-857#15."""
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


@pytest.fixture
async def open_task(db_session: AsyncSession, task_actor: Actor, task: Task) -> Task:
    """Задача `TRK-1`, переведённая в `open`."""
    await tasks_service.transition_task(db_session, task, actor=task_actor, to="open")
    return task


async def test_every_kind_of_target_comes_with_its_title_and_a_url_without_one(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Задача, запись задачи, запись проекта, запись области, обсуждение и запись обсуждения
    называются заголовком цели; URL идёт как есть, без `title`."""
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
        task_entry = await call(
            session, "add_entry", key=key, type="finding", title="Находка задачи", body="b"
        )
        project_entry = await call(
            session, "add_project_entry", key="TRK", type="decision", title="Решение проекта"
        )
        area_entry = await call(
            session, "add_project_entry", key="TRK/core", type="finding", title="Находка области"
        )
        asked = await call(
            session, "ask", key=key, addressees=["owner"], title="Вопрос обсуждения", body="b"
        )
        discussion = asked["discussion"]
        refs = [
            neighbour["key"],
            f"{key}#{task_entry['no']}",
            f"TRK#{project_entry['no']}",
            f"TRK/core#{area_entry['no']}",
            discussion,
            f"{discussion}#{asked['no']}",
            "https://example.com/page#part",
        ]
        filed = await call(
            session, "add_entry", key=key, type="note", title="Сводка ссылок", refs=refs
        )
        read = await call(session, "read_entries", key=key, nos=[filed["no"]])

    [item] = read["items"]
    assert [ref["ref"] for ref in item["refs"]] == refs
    titles = [ref.get("title") for ref in item["refs"]]
    assert titles[:5] == [
        "Соседняя задача",
        "Находка задачи",
        "Решение проекта",
        "Находка области",
        titles[4],
    ]
    assert titles[4]
    assert titles[5] == "Вопрос обсуждения"
    assert item["refs"][6] == {"ref": "https://example.com/page#part"}


async def test_a_title_over_the_limit_is_cut_and_names_its_full_length(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Название длиннее предела режется на `…` и называет полную длину в `title_length`;
    целое название ключа `title_length` не несёт."""
    key = open_task.key
    long_title = "Д" * 255
    async with mcp_session(task_secret) as session:
        long = await call(session, "add_entry", key=key, type="finding", title=long_title)
        short = await call(session, "add_entry", key=key, type="finding", title="Короткое")
        filed = await call(
            session,
            "add_entry",
            key=key,
            type="note",
            title="Две ссылки",
            refs=[f"{key}#{long['no']}", f"{key}#{short['no']}"],
        )
        [item] = (await call(session, "read_entries", key=key, nos=[filed["no"]]))["items"]

    cut, whole = item["refs"]
    assert len(cut["title"]) == REF_TITLE_LIMIT and cut["title"].endswith("…")
    assert cut["title"][:-1] == long_title[: REF_TITLE_LIMIT - 1]
    assert cut["title_length"] == 255
    assert whole == {"ref": f"{key}#{short['no']}", "title": "Короткое"}


async def test_a_draft_names_the_lifting_entry_with_its_title(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """`lifted_by` черновика — тот же вид ссылки: адрес и заголовок поднявшей записи."""
    key = open_task.key
    async with mcp_session(task_secret) as session:
        draft = await call(
            session, "add_entry", key=key, type="decision", title="Черновик", draft_for="TRK/core"
        )
        lift = await call(
            session,
            "add_project_entry",
            key="TRK/core",
            type="decision",
            title="Поднявшее решение",
            refs=[f"{key}#{draft['no']}"],
        )
        [item] = (await call(session, "read_entries", key=key, nos=[draft["no"]]))["items"]

    assert item["lifted_by"] == [{"ref": f"TRK/core#{lift['no']}", "title": "Поднявшее решение"}]


async def test_the_other_readers_of_an_entry_name_the_targets_too(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """`read_project_entries` (и дело обсуждения) и `wait_journal` отдают ссылки тем же видом."""
    key = open_task.key
    async with mcp_session(task_secret) as session:
        target = await call(session, "add_entry", key=key, type="finding", title="Цель ссылки")
        address = f"{key}#{target['no']}"
        await call(
            session,
            "add_project_entry",
            key="TRK",
            type="note",
            title="Заметка проекта",
            refs=[address],
        )
        await call(
            session,
            "add_summary",
            key=key,
            done="Сделано",
            remaining="Остаток",
            blockers="нет",
            next_step="Шаг",
        )
        project_case = await call(session, "read_project_entries", key="TRK", types=["note"])
        journal = await call(session, "wait_journal", task=key, types=["finding"], timeout=0)
        asked = await call(
            session, "ask", key=key, addressees=["owner"], title="Вопрос", refs=[address]
        )
        package = await call(session, "get_task", key=key)
        question = await call(
            session, "read_project_entries", key=asked["discussion"], types=["question"]
        )

    expected = {"ref": address, "title": "Цель ссылки"}
    assert project_case["items"][-1]["refs"] == [expected]
    assert asked["no"] >= 1
    # Вопросы обсуждений в `get_task` числом (TRK-866): их ссылки читает дело обсуждения.
    assert "discussions" not in package
    assert [item["refs"] for item in question["items"]] == [[expected]]
    assert [item["no"] for item in journal["items"]] == [target["no"]]


async def test_a_target_in_a_project_closed_to_the_agent_has_no_title(
    db_session: AsyncSession,
    main_actor: Actor,
    mcp_session: Connect,
    task_secret: str,
    project: Project,
    task: Task,
) -> None:
    """Агент, которому закрыт `TRK`, читает запись открытого `OPS` со ссылкой на `TRK-1`:
    ссылка названия не несёт, ссылка на открытую цель его несёт."""
    ops = await projects_service.create_project(
        db_session, actor=main_actor, key="OPS", title="Открытый"
    )
    ops_task = await make_task(
        db_session, actor=main_actor, project=ops, title="Открытая задача", description="OPS"
    )
    agent: Participant = await participants_service.register_participant(
        db_session, actor=TRACKER_ACTOR, kind=ParticipantKind.AGENT, name="ranger"
    )
    await ParticipantProjectRepository(db_session).replace_access(
        agent, ProjectAccessMode.EXCEPT, [project.id]
    )
    issued = await tokens_service.issue_token(
        db_session, actor=TRACKER_ACTOR, participant=agent, name="ranger", kind=TokenKind.KEY
    )
    async with mcp_session(task_secret) as session:
        filed = await call(
            session,
            "add_entry",
            key=ops_task.key,
            type="note",
            title="Две цели",
            refs=[task.key, ops_task.key],
        )
        owner_view = await call(session, "read_entries", key=ops_task.key, nos=[filed["no"]])
    async with mcp_session(issued.secret) as session:
        closed_view = await call(session, "read_entries", key=ops_task.key, nos=[filed["no"]])

    assert owner_view["items"][0]["refs"][0] == {"ref": task.key, "title": task.title}
    closed, opened = closed_view["items"][0]["refs"]
    assert "title" not in closed
    assert opened == {"ref": ops_task.key, "title": "Открытая задача"}


def _worst_entry(ref_count: int) -> EntryView:
    """Запись с каждым полем на пределе ссылок: название 255, `MAX_REFS` ссылок с названием
    на пределе и `title_length`, тело и нагрузка пусты (их предел — дело TRK-808/848)."""
    worst_ref = "ABCDEFGHIJKLMNOP/abcdefghijklmnopqrstuvwxyzabcdef#999999"
    refs = [ref_view(worst_ref, {worst_ref: "ы" * 255}) for _ in range(ref_count)]
    return EntryView(
        id="00000000-0000-0000-0000-000000000000",
        seq=999_999_999,
        no=999_999,
        task_key="ABCDEFGHIJKLMNOP-999999",
        project_key=None,
        type="finding",
        author=AuthorView(kind="agent", signature="я" * PARTICIPANT_NAME_MAX),
        title="ы" * 255,
        body="",
        payload={},
        refs=refs,
        created_at=datetime(2026, 11, 29, 21, 45, 38, tzinfo=UTC),
        action_id="00000000-0000-0000-0000-000000000000",
    )


def test_the_ref_titles_grow_an_entry_by_a_measured_amount_and_the_page_that_fits() -> None:
    """Измерение, а не таблица (TRK-857#25): запись с `MAX_REFS` ссылками на пределе без тела
    вырастает от названий на известную величину, а страница таких записей из N укладывается в
    окно. Число N — наибольшее, при котором страница с курсором на пределе не длиннее окна."""
    bare = compact_length(_worst_entry(0).model_dump(mode="json"))
    full = compact_length(_worst_entry(MAX_REFS).model_dump(mode="json"))
    cursor = "c" * 170

    def page(count: int) -> int:
        shown = [_worst_entry(MAX_REFS) for _ in range(count)]
        stub = PageView[EntryView](items=shown, next_cursor=cursor)
        return compact_length(stub.model_dump(mode="json"))

    largest = max(count for count in range(1, 60) if page(count) <= WINDOW)

    assert (full - bare) / MAX_REFS <= 200, (
        "a ref with its title at the limit is longer than the budget"
    )
    assert largest == 3
    assert page(largest) <= WINDOW < page(largest + 1)


def test_a_ref_without_a_known_title_stays_bare() -> None:
    """Строка, названия которой нет, остаётся `{ref}`: ни `title`, ни `title_length`."""
    assert ref_view("TRK-1", {}).model_dump() == {"ref": "TRK-1"}
    assert ref_view("TRK-1", None).model_dump() == {"ref": "TRK-1"}
    assert RefView(ref="x", title="y").model_dump() == {"ref": "x", "title": "y"}
