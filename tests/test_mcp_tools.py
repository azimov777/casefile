"""Инструменты MCP через настоящий клиент SDK.

Каждый инструмент проверяется вызовом по протоколу, а не вызовом функции: половина того,
что может сломаться, живёт не в теле инструмента. Это разбор аргументов по схеме, разбор
заголовка с токеном, промежуточные слои и свёртка результата — и всё это в тесте на
функцию не попадает вовсе.

## Что здесь проверяется помимо самих действий

- **Состав `tools/list` зависит от набора токена.** Список — не безопасность (отказ всё
  равно случится при вызове), а контекст модели: недоступный инструмент в списке это
  прочитанное зря описание и повод попробовать то, что не получится.
- **Отказ приходит тем же кодом, что и в REST.** Он и приходит оттуда же — из единой
  точки прав, а не из своей проверки в слое MCP.
- **Пакет преемника совпадает с ответом REST поле в поле.** Агент и человек обязаны
  видеть одну и ту же задачу: расхождение разбиралось бы как «почему агент решил иначе,
  чем показывал интерфейс», и упиралось бы в два разных ответа на один вопрос.
"""

import json
import re
import uuid
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

import jsonschema
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.author import created_by_columns
from app.db.models.entry import Entry
from app.db.models.project import Project
from app.db.models.task import Task
from app.db.repositories import EntryRepository
from app.domain.authors import AuthorKind
from app.domain.case import EntryType
from app.domain.errors import InvalidSearchQueryError
from app.domain.links import LinkKind
from app.domain.participants import ParticipantKind
from app.domain.query_language import QUERY_EXAMPLES, QUERY_WRONG_SHAPE, parse_query
from app.domain.search import (
    Condition,
    Node,
    Operator,
    SearchFilter,
    searchable_names,
    selectable_names,
)
from app.domain.tasks import MAX_TASK_KEY_LENGTH, PARENT_GOAL_LIMIT, feature_names
from app.domain.write_limits import TASK_GOAL
from app.mcp.tools.links.list_task_links import MAX_LINKS_PAGE
from app.mcp.tools.tasks.search_tasks import DEFAULT_SEARCH_FIELDS, FieldsArg, QueryArg
from app.mcp.tools.tasks.views import FeaturesView
from app.services import case as case_service
from app.services import links as links_service
from app.services import participants as participants_service
from app.services import projects as projects_service
from app.services import tasks as tasks_service
from app.services import tokens as tokens_service
from app.services.auth import TRACKER_ACTOR, Actor
from conftest import (
    Connect,
    call,
    legacy_question,
    make_task,
    package_as_mcp,
    refuse,
    tool_text,
    without_empty_standing,
    without_targets,
)

#: Инструменты рабочего цикла — ровно те, что перечислены в TRK#181.
TASK_TOOLS = {
    "get_task",
    "get_task_brief",
    "get_task_case",
    "read_entries",
    "list_task_entries",
    "search_tasks",
    "create_task",
    "update_task",
    "transition",
    "close_task",
    "add_summary",
    "add_entry",
    "ask",
    "answer",
    "add_verdict",
    "resolve",
    "read_project_entries",
    "list_project_entries",
    "get_project_case",
    "get_area_case",
    "get_discussion_case",
    "add_project_entry",
    "add_conclusion",
    "close_discussion",
    "list_discussions",
    "link",
    "unlink",
    "list_task_links",
    "list_see_also",
    "list_task_decisions",
    "get_project",
    "list_attributes",
    "list_projects",
    "list_areas",
    "list_participants",
    "set_attribute",
    "remove_attribute",
    "wait_journal",
    "list_skills",
    "get_skill",
    "request_file_upload",
    "request_file_replace",
    "read_file",
    "list_files",
    "delete_file",
    "delete_files",
}

#: Что прежде открывал набор `main` (наборов больше нет, TRK-471).
#: Выпуска токенов среди них нет намеренно.
MAIN_TOOLS = {
    "create_project",
    "update_project",
    "archive_project",
    "restore_project",
    "move_task",
    "register_participant",
    "update_participant",
}

#: «Сделано» из двух строк: заголовок сводки — только первая из них. Строки
#: собираются соединением, а не одним литералом с `\n`: escape внутри русского текста
#: читается хуже, чем список строк.
DONE_LINES = ("Нашёл, где сгорает номер", "вторая строка")

#: Поля короткого ответа подшивающего инструмента (TRK-35): всё, чего агент не знал,
#: и ничего из присланного им.
APPENDED_FIELDS = {"no", "seq", "task_key", "author", "title", "created_at"}

#: Сводка, которой закрывают задачу в тестах закрытия.
CLOSING_SUMMARY = {
    "done": "Проверки прогнаны, выход готов",
    "remaining": "Ничего",
    "blockers": "Нет",
    "next_step": "Шагов нет, задача закрыта",
    "unmeasured": "Живая проверка на проде не гонялась, риск считаю теоретическим",
}

#: Аргументы, с которыми зовётся каждый инструмент, прежде открытый набором `main`.
MAIN_TOOL_CALLS: dict[str, dict[str, Any]] = {
    "create_project": {"key": "OPS", "title": "Эксплуатация"},
    "update_project": {"key": "TRK", "title": "Другое название"},
    "archive_project": {"key": "TRK", "reason": "Заброшен"},
    "restore_project": {"key": "TRK", "reason": "Снова нужен"},
    "move_task": {
        "key": "TRK-1",
        "project": "OPS",
        "area": "OPS/core",
        "reason": "Проекты объединены",
    },
    "register_participant": {"kind": "agent", "name": "nightly_bot"},
    "update_participant": {"name": "owner", "description": "Другое описание"},
}


@pytest.fixture
async def open_task(db_session: AsyncSession, task_actor: Actor, task: Task) -> Task:
    """Задача `TRK-1`, переведённая в `open`: с неё начинается рабочий цикл агента."""
    await tasks_service.transition_task(db_session, task, actor=task_actor, to="open")
    return task


# --- Состав набора --------------------------------------------------------------------


async def test_any_token_sees_every_tool(mcp_session: Connect, task_secret: str) -> None:
    """Обзорная проверка 1: наборов нет, токен видит рабочий цикл и реестры вместе."""
    async with mcp_session(task_secret) as session:
        listed = {tool.name for tool in (await session.list_tools()).tools}

    assert listed == TASK_TOOLS | MAIN_TOOLS


async def test_an_agent_token_calls_every_tool_that_main_once_opened(
    mcp_session: Connect,
    db_session: AsyncSession,
    project: Project,
    task: Task,
) -> None:
    """Токен участника-агента зовёт все семь инструментов, которые открывал `main`.

    Задача `TRK-1` нужна переносу. Вызовы идут по порядку `MAIN_TOOL_CALLS`: проект правится,
    архивируется и восстанавливается, и лишь затем в него переносят задачу.
    """
    del project, task
    agent = await participants_service.register_participant(
        db_session, actor=TRACKER_ACTOR, kind=ParticipantKind.AGENT, name="worker"
    )
    issued = await tokens_service.issue_token(
        db_session, actor=TRACKER_ACTOR, participant=agent, name="worker"
    )
    async with mcp_session(issued.secret) as session:
        assert {tool.name for tool in (await session.list_tools()).tools} >= MAIN_TOOLS
        for name, arguments in MAIN_TOOL_CALLS.items():
            await call(session, name, **arguments)
            if name == "create_project":
                # Область нового проекта: перенос ниже обязан назвать область целевого.
                await call(session, "create_project", key="OPS/core", title="Основа")


async def test_an_unknown_token_is_refused_before_the_list_is_built(
    mcp_session: Connect,
) -> None:
    """Неизвестный токен получает отказ, а не пустой список.

    Пустой список неотличим от сервера без инструментов, и агент искал бы поломку не там.
    """
    # С TRK-448 отказ приходит `401` транспорта уже на рукопожатии (`app/mcp/oauth.py`,
    # причина проверена в `tests/test_mcp_server.py`); клиент SDK поднимает его ошибкой.
    with pytest.raises(Exception) as failure:
        async with mcp_session("trk_unknown") as session:
            await session.list_tools()

    assert "error response" in repr(failure.value)


# --- Аннотации протокола (TRK-128) -----------------------------------------------------

#: Ожидаемые `(readOnlyHint, destructiveHint, idempotentHint)` каждого инструмента.
#: `openWorldHint` сюда не входит — он один и тот же (`False`) у всех и проверяется
#: отдельной строкой: сервер работает с данными установки, а не с внешним миром, ни в
#: одном инструменте. Правило по каждому хинту — `TRK/mcp#25`, «Аннотации
#: протокола ставятся по поведению вызова».
TOOL_ANNOTATIONS: dict[str, tuple[bool, bool, bool]] = {
    # Читающие: ничего не меняют, повтор всегда безопасен.
    "get_task": (True, False, True),
    "get_task_brief": (True, False, True),
    "get_task_case": (True, False, True),
    "get_project_case": (True, False, True),
    "get_area_case": (True, False, True),
    "get_discussion_case": (True, False, True),
    "search_tasks": (True, False, True),
    "get_project": (True, False, True),
    "list_attributes": (True, False, True),
    "list_projects": (True, False, True),
    "list_skills": (True, False, True),
    "get_skill": (True, False, True),
    "list_areas": (True, False, True),
    "list_participants": (True, False, True),
    "list_discussions": (True, False, True),
    "read_entries": (True, False, True),
    "list_task_entries": (True, False, True),
    "read_project_entries": (True, False, True),
    "list_project_entries": (True, False, True),
    "wait_journal": (True, False, True),
    "list_files": (True, False, True),
    # Выдача файла: повтор безопасен и даёт то же, но каждая выдача ставит файлу отметку
    # «последний раз открыт» — читающей её не назвать (TRK-737).
    "read_file": (False, False, True),
    # Ссылка на загрузку: ничего не стирает до самой загрузки, повтор выдаёт новую ссылку.
    "request_file_upload": (False, False, False),
    "request_file_replace": (False, False, False),
    # Удаление файла: байты стираются, остаётся надгробие; повтор отказывает `file_deleted`.
    "delete_file": (False, True, False),
    # Удаление по отбору: повтор отказывает `file_count_mismatch`, не идемпотентен.
    "delete_files": (False, True, False),
    # Подшивающие и переводящие: дело только дописывается — не разрушают, — но без
    # ключа идемпотентности повтор с теми же аргументами не гарантирует то же
    # состояние: заводит вторую запись/объект или отказывает конфликтом или
    # неприменимым переходом.
    "create_task": (False, False, False),
    "create_project": (False, False, False),
    "register_participant": (False, False, False),
    "add_entry": (False, False, False),
    "add_project_entry": (False, False, False),
    "add_summary": (False, False, False),
    "ask": (False, False, False),
    "answer": (False, False, False),
    "add_conclusion": (False, False, False),
    "close_discussion": (False, False, False),
    "resolve": (False, False, False),
    "add_verdict": (False, False, False),
    "link": (False, False, False),
    "unlink": (False, False, False),
    "list_task_links": (True, False, True),
    "list_see_also": (True, False, True),
    "list_task_decisions": (True, False, True),
    "transition": (False, False, False),
    "close_task": (False, False, False),
    # Архив и восстановление: повтор без ключа отвечает `project_archived` или
    # `project_not_archived`; причина остаётся записью в деле — не разрушают (TRK-159).
    "archive_project": (False, False, False),
    "restore_project": (False, False, False),
    # Перенос: повтор без ключа отвечает `task_already_in_project`; прежний ключ остаётся
    # в `previous_keys`, а ход — записью `moved` — не разрушает (TRK-172).
    "move_task": (False, False, False),
    # Снятие атрибута: без ключа повтор отвечает `attribute_not_found`; последнее значение
    # остаётся в `attribute_removed` — не разрушает (TRK-157).
    "remove_attribute": (False, False, False),
    # Частичная правка задачи: то же значение второй раз не подшивает запись и не
    # поднимает версию — идемпотентна; не разрушает ничего, потому что правка хранит
    # `before`/`after` в `section_changed`/`field_changed`.
    "update_task": (False, False, True),
    # Правка карточки проекта — так же: с TRK-156 у проекта есть дело, и прежние
    # название и описание остаются в `field_changed`.
    "update_project": (False, False, True),
    # Значение атрибута: то же значение второй раз ничего не подшивает; прежнее значение
    # остаётся в `attribute_changed` — не разрушает (TRK-157).
    "set_attribute": (False, False, True),
    # Правка участника: идемпотентна тем же способом, но у участника нет дела — прежнее
    # описание перезаписывается без следа. Разрушающее обновление в буквальном смысле хинта.
    "update_participant": (False, True, True),
}


async def test_every_tool_carries_honest_protocol_annotations(
    mcp_session: Connect, main_secret: str
) -> None:
    """Обзорная проверка 1 TRK-128: аннотации `tools/list` совпадают с ожидаемым набором.

    Сравнение множеств ловит рассинхрон в обе стороны: инструмент, заведённый завтра без
    записи здесь, проваливает проверку сам, а не остаётся немым до жалобы каталога.
    """
    async with mcp_session(main_secret) as session:
        listed = {tool.name: tool for tool in (await session.list_tools()).tools}

    assert set(listed) == set(TOOL_ANNOTATIONS)

    for name, (read_only, destructive, idempotent) in TOOL_ANNOTATIONS.items():
        annotations = listed[name].annotations
        assert annotations is not None, f"{name}: аннотации не объявлены"
        assert annotations.read_only_hint is read_only, f"{name}: readOnlyHint"
        assert annotations.destructive_hint is destructive, f"{name}: destructiveHint"
        assert annotations.idempotent_hint is idempotent, f"{name}: idempotentHint"
        assert annotations.open_world_hint is False, f"{name}: openWorldHint"


async def test_every_tool_declares_title_and_all_four_hints(
    mcp_session: Connect, main_secret: str
) -> None:
    """TRK-443: у каждого инструмента `tools/list` есть `title` и все четыре подсказки.

    Полнота, а не значения: значения держит `TOOL_ANNOTATIONS`. Подсказка, оставшаяся
    `None`, для клиента означает умолчание протокола (деструктивный, открытый мир), то есть
    молчаливо худшее допущение.
    """
    async with mcp_session(main_secret) as session:
        listed = (await session.list_tools()).tools

    assert listed
    for tool in listed:
        annotations = tool.annotations
        assert annotations is not None, f"{tool.name}: аннотации не объявлены"
        assert tool.title and tool.title.strip(), f"{tool.name}: нет title"
        assert annotations.title == tool.title, f"{tool.name}: annotations.title"
        for hint in ("read_only_hint", "destructive_hint", "idempotent_hint", "open_world_hint"):
            assert isinstance(getattr(annotations, hint), bool), f"{tool.name}: {hint} не задан"


# --- Лишний аргумент ------------------------------------------------------------------

#: Имя, которого нет и не будет ни у одного инструмента.
NOT_AN_ARGUMENT = "not_an_argument"


async def test_every_tool_refuses_an_argument_it_does_not_declare(
    mcp_session: Connect, main_secret: str
) -> None:
    """Обзорная проверка 2: лишний аргумент — отказ с его именем, у **каждого** инструмента.

    Список берётся из `tools/list`, а не перечисляется здесь: запрет объявлен один раз, на
    базовой модели аргументов (`app/mcp/toolset.py`), и инструмент, заведённый завтра,
    обязан попасть под проверку сам. Перечень имён в тесте отменил бы это свойство ровно
    в тот день, когда оно понадобится.

    Схема проверяется вместе с поведением: агент выбирает аргументы **до** вызова, и
    объявленный `additionalProperties: false` — единственное, из чего он узнаёт о запрете
    заранее.
    """
    async with mcp_session(main_secret) as session:
        listed = (await session.list_tools()).tools
        assert listed, "список инструментов пуст: проверять нечего"

        for tool in listed:
            assert tool.input_schema.get("additionalProperties") is False, (
                f"{tool.name}: схема не объявляет запрета лишнего"
            )
            failure = await refuse(session, tool.name, **{NOT_AN_ARGUMENT: "x"})
            assert NOT_AN_ARGUMENT in failure, f"{tool.name}: отказ не называет аргумент: {failure}"
            assert "extra_forbidden" in failure, f"{tool.name}: {failure}"
            # TRK-702: отказ называет принимаемые аргументы из схемы самого инструмента.
            for accepted in tool.input_schema.get("properties", {}):
                assert f"`{accepted}`" in failure, f"{tool.name}: нет `{accepted}`: {failure}"


async def test_create_task_with_a_section_at_the_top_level_files_nothing(
    mcp_session: Connect, main_secret: str, project: Project
) -> None:
    """Тот самый случай: разделы присланы верхним уровнем вместо вложенного `sections`.

    Ловилось живьём (`TRK-22`): вызов отвечал успехом и заводил задачу с пятью **пустыми**
    разделами. Поэтому здесь проверяется не только текст отказа, но и то, что задачи не
    появилось: молчаливо заведённая пустая задача — и есть цена этой ошибки.
    """
    key = project.key
    async with mcp_session(main_secret) as session:
        before = await call(session, "search_tasks", project=[key], fields=["key"])

        failure = await refuse(
            session,
            "create_task",
            project=key,
            title="Разделы верхним уровнем",
            description="Проверка отказа",
            goal="Цель, присланная мимо sections",
        )

        after = await call(session, "search_tasks", project=[key], fields=["key"])

    assert "goal" in failure, failure
    assert "extra_forbidden" in failure, failure
    assert [item["key"] for item in after["items"]] == [item["key"] for item in before["items"]]
    # TRK-702: и где лежит присланное мимо — во вложенном аргументе.
    assert "`goal` is a field of the argument `sections`" in failure, failure


async def test_an_argument_refusal_names_the_accepted_arguments_and_the_nested_field(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """TRK-702: `add_summary` с лишним `body` называет все свои аргументы; `close_task` с
    `done` верхним уровнем — вложенное поле `summary`, и задача остаётся в работе."""
    key = open_task.key
    async with mcp_session(task_secret) as session:
        await call(session, "transition", key=key, to="in_progress")
        extra = await refuse(
            session,
            "add_summary",
            key=key,
            done="d",
            remaining="r",
            blockers="b",
            next_step="n",
            body="лишнее",
        )
        misplaced = await refuse(session, "close_task", key=key, done="Закрыл")
        package = await call(session, "get_task_brief", key=key)

    assert "extra_forbidden" in extra
    for name in ("key", "done", "remaining", "blockers", "next_step"):
        assert f"`{name}`" in extra, extra
    assert "`done` is a field of the argument `summary`" in misplaced, misplaced
    assert package["state"]["status"] == "in_progress"


# --- Чтение задачи --------------------------------------------------------------------


async def test_get_task_returns_the_same_package_as_rest(
    mcp_session: Connect,
    auth_client: AsyncClient,
    task_secret: str,
    open_task: Task,
) -> None:
    """Обзорная проверка 3: пакет преемника совпадает с ответом REST поле в поле."""
    async with mcp_session(task_secret) as session:
        await call(
            session,
            "add_summary",
            key=open_task.key,
            done="Прочитал дело",
            remaining="Починить выдачу номера",
            blockers="Ничего",
            next_step="Перенести вызов next_task_number в конец create_task",
        )
        from_mcp = await call(session, "get_task", key=open_task.key)

    response = await auth_client.get(f"/api/v1/tasks/{open_task.key}")
    assert response.status_code == 200, response.text

    assert without_targets(from_mcp) == package_as_mcp(
        without_empty_standing(response.json()["data"])
    )


async def test_every_tool_declares_the_shape_of_its_answer(
    mcp_session: Connect, main_secret: str
) -> None:
    """Обзорная проверка 2: у каждого инструмента есть `outputSchema`, и она не пустая.

    Перебором всего `tools/list`, а не выборочно: форму ответа объявляет возвращаемый
    тип функции, и инструмент, заведённый завтра без него, обязан провалить эту проверку
    сам. Схема проверяется и по существу — объект со свойствами: `dict[str, Any]` в
    возвращаемом типе дал бы «объект чего угодно», то есть объявление без содержания.
    """
    async with mcp_session(main_secret) as session:
        listed = (await session.list_tools()).tools
        assert listed, "список инструментов пуст: проверять нечего"

    for tool in listed:
        schema = tool.output_schema
        assert schema is not None, f"{tool.name}: форма ответа не объявлена"
        assert schema.get("type") == "object", f"{tool.name}: {schema}"
        assert schema.get("properties"), f"{tool.name}: объявлен объект без полей"


async def test_the_answer_of_get_task_matches_its_own_declared_schema(
    mcp_session: Connect,
    auth_client: AsyncClient,
    task_secret: str,
    main_secret: str,
    open_task: Task,
) -> None:
    """Обзорная проверка 3: ответ сходится со своей схемой и с REST поле в поле.

    Схема берётся у самого инструмента, из `tools/list`, а не пишется здесь: проверка
    обязана сверять ответ с тем, что объявлено агенту, а не с отдельным ожиданием,
    которое разъедется с объявлением при первой же правке.
    """
    del main_secret
    async with mcp_session(task_secret) as session:
        declared = {tool.name: tool.output_schema for tool in (await session.list_tools()).tools}
        from_mcp = await call(session, "get_task", key=open_task.key)

    jsonschema.validate(from_mcp, declared["get_task"])

    response = await auth_client.get(f"/api/v1/tasks/{open_task.key}")
    assert response.status_code == 200, response.text
    assert without_targets(from_mcp) == package_as_mcp(response.json()["data"])


async def test_get_task_carries_the_latest_entries_and_the_transitions_of_the_table(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Вход в задачу: шапки последних записей дела и переходы приезжают одним вызовом."""
    async with mcp_session(task_secret) as session:
        package = await call(session, "get_task", key=task.key)

    assert package["task"]["key"] == task.key
    assert [heading["type"] for heading in package["last_entries"]] == ["created"]
    assert package["transitions"] == ["open", "cancelled"]
    assert package["features"] == {
        "blocked": False,
        "deferred": False,
        "open_questions": 0,
        "open_blocking_questions": 0,
        "open_remarks": 0,
        "open_warnings": 0,
        "open_drafts": 0,
        "last_summary_at": None,
        # В деле только служебная `created`: записей агента ещё нет, признак пуст.
        "last_entry_at": None,
    }


async def test_transitions_are_the_table_and_not_the_moves_that_would_pass_now(
    mcp_session: Connect, task_secret: str, open_task: Task, project: Project
) -> None:
    """`transitions` называет ходы по таблице; валидации считаются в момент перехода.

    Закрепляет семантику, а не текст: у заблокированной задачи `in_progress` в списке
    стоит, а сам ход отклоняется. Считать валидации при чтении отказались осознанно
    (`allowed_transitions` в `app/domain/tasks.py`) — это дорого и устаревает, пока агент
    думает. Вопрос «пустят ли» закрывает признак `blocked`.
    """
    del project
    key = open_task.key
    async with mcp_session(task_secret) as session:
        blocker = await call(
            session,
            "create_task",
            project="TRK",
            area="TRK/core",
            title="Блокер",
            description="Пока не закрыт",
        )
        await call(session, "link", key=key, kind="blocked_by", other=blocker["key"])
        package = await call(session, "get_task", key=key)
        refused = await refuse(session, "transition", key=key, to="in_progress")

    assert "in_progress" in package["transitions"]
    assert package["features"]["blocked"] is True
    assert "task_blocked" in refused


async def test_transition_refuses_waiting_by_the_value_check(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Обзорная проверка 1 TRK-573 через MCP: `to="waiting"` не проходит проверку значения.

    Статус снят без псевдонима: схема аргумента `to` в `tools/list` его не перечисляет, а
    вызов с ним — отказ проверки аргументов, где допустимые значения названы без
    `waiting`. Задача остаётся в `open`.
    """
    key = open_task.key
    async with mcp_session(task_secret) as session:
        listed = {tool.name: tool for tool in (await session.list_tools()).tools}
        refused = await refuse(session, "transition", key=key, to="waiting")
        package = await call(session, "get_task", key=key)

    declared = listed["transition"].input_schema["properties"]["to"]["enum"]
    assert declared == ["backlog", "open", "in_progress", "done", "cancelled"]
    allowed = re.search(r"Input should be (.+?) \[type=enum", refused)
    assert allowed is not None, refused
    assert allowed.group(1) == "'backlog', 'open', 'in_progress', 'done' or 'cancelled'"
    assert package["task"]["status"] == "open"


async def test_transition_refuses_work_over_an_open_question_of_its_discussion(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Обзорная проверка 4 TRK-573 через MCP, с TRK-671 — вопросом в обсуждении: отказ
    называет код и адрес вопроса `TRK~1#2`, ответ по адресу обсуждения открывает вход.

    Тот же сценарий, что у REST: инструмент зовёт ту же функцию сервиса, и отказ доходит
    до агента кодом и `details`, а не пересказом.
    """
    key = open_task.key
    async with mcp_session(task_secret) as session:
        question = await call(session, "ask", key=key, addressees=["owner"], title="Держит")
        refused = await refuse(session, "transition", key=key, to="in_progress")
        await call(
            session,
            "answer",
            key=question["discussion"],
            question_no=question["no"],
            body="Решено",
        )
        moved = await call(session, "transition", key=key, to="in_progress")

    assert "task_has_open_blocking_questions" in refused
    assert f'"questions": ["{question["discussion"]}#{question["no"]}"]' in refused
    assert moved["status"] == "in_progress"


async def test_read_entries_filters_the_case_the_same_way_rest_does(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Тела записей читаются точечно: по номерам, по типу, после номера."""
    async with mcp_session(task_secret) as session:
        await call(
            session,
            "add_entry",
            key=open_task.key,
            type="finding",
            title="Номер выдаётся до валидации",
            body="Вызов стоит первым в `create_task`",
        )
        by_type = await call(session, "read_entries", key=open_task.key, types=["finding"])
        after = await call(session, "read_entries", key=open_task.key, after_no=1)

    assert [item["title"] for item in by_type["items"]] == ["Номер выдаётся до валидации"]
    assert by_type["items"][0]["body"] == "Вызов стоит первым в `create_task`"
    assert [item["type"] for item in after["items"]] == ["status_changed", "finding"]
    assert by_type["next_cursor"] is None


# --- Отбор ----------------------------------------------------------------------------


async def test_search_tasks_asks_for_a_narrow_set_of_fields_by_default(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Полная задача с пятью разделами съела бы контекст ровно там, где агент выбирает."""
    async with mcp_session(task_secret) as session:
        found = await call(session, "search_tasks", project=["TRK"])

    assert [item["key"] for item in found["items"]] == [task.key]
    assert set(found["items"][0]) == set(DEFAULT_SEARCH_FIELDS)


async def test_search_tasks_understands_the_query_language_and_the_arguments_alike(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Строка и аргументы — один путь исполнения, а не две похожие реализации."""
    async with mcp_session(task_secret) as session:
        by_query = await call(
            session,
            "search_tasks",
            query="project: TRK and status: open and blocked: false and open_blocking_questions: 0",
        )
        by_arguments = await call(
            session,
            "search_tasks",
            project=["TRK"],
            status=["open"],
            blocked=False,
            open_blocking_questions=0,
            open_remarks=0,
        )
        by_assignee = await call(session, "search_tasks", assignee=["owner"])
        empty_assignee = await call(session, "search_tasks", assignee=["empty()"])

    assert by_query == by_arguments
    assert [item["key"] for item in by_query["items"]] == [open_task.key]
    assert open_task.key in [item["key"] for item in by_assignee["items"]]
    assert open_task.key not in [item["key"] for item in empty_assignee["items"]]


async def test_search_tasks_asks_about_the_tasks_the_session_names(
    mcp_session: Connect,
    task_secret: str,
    db_session: AsyncSession,
    task_actor: Actor,
    project: Project,
    task: Task,
) -> None:
    """Ключи списком: сессия называет свои дела и получает их состояние одним вызовом.

    И строка, и аргумент отвечают одинаково: у одного вопроса не бывает двух ответов в
    зависимости от того, как его задали. Третья задача в том же проекте нужна, чтобы
    отбор было чем провалить: без неё выдача «все задачи» совпала бы с названной парой.
    """
    second = await make_task(
        db_session,
        actor=task_actor,
        project=project,
        title="Второе дело сессии",
        description="Есть",
    )
    outsider = await make_task(
        db_session,
        actor=task_actor,
        project=project,
        title="Задача, про которую не спрашивали",
        description="Есть",
    )
    keys = sorted([task.key, second.key])
    alien = outsider.key
    async with mcp_session(task_secret) as session:
        by_argument = await call(session, "search_tasks", key=keys, fields=["key"])
        by_query = await call(
            session, "search_tasks", query=f"key: in {keys[0]}, {keys[1]}", fields=["key"]
        )
        missing = await refuse(session, "search_tasks", key=["TRK-9999"])

    assert sorted(item["key"] for item in by_argument["items"]) == keys
    assert alien not in [item["key"] for item in by_argument["items"]]
    assert by_query == by_argument
    assert "search_value_invalid" in missing


async def test_search_tasks_returns_the_same_rows_as_rest(
    mcp_session: Connect,
    auth_client: AsyncClient,
    task_secret: str,
    open_task: Task,
) -> None:
    """Проверка 3 задачи 32: строка выдачи MCP совпадает с REST поле в поле.

    Признаки в строке — самое лёгкое место разойтись: их сериализуют два разных слоя
    (`app/mcp/tools/tasks/search_tasks.py` и `app/api/schemas/search.py`), а считает один
    запрос. Пока сравнение зелёное, агент и человек выбирают задачу по одним и тем же
    числам.
    """
    fields = ["title", "status", "features"]
    async with mcp_session(task_secret) as session:
        from_mcp = await call(session, "search_tasks", project=["TRK"], fields=fields, sort=["key"])

    response = await auth_client.get(
        "/api/v1/tasks", params={"project": "TRK", "fields": fields, "sort": "key"}
    )
    assert response.status_code == 200, response.text

    assert from_mcp["items"] == response.json()["data"]
    assert from_mcp["items"][0]["features"] == {
        "blocked": False,
        "deferred": False,
        "open_questions": 0,
        "open_blocking_questions": 0,
        "open_remarks": 0,
        "open_warnings": 0,
        "open_drafts": 0,
        "last_summary_at": None,
        # В деле только служебная `created`: записей агента ещё нет, признак пуст.
        "last_entry_at": None,
    }


async def test_search_tasks_names_the_parent_and_leaves_it_out_when_not_asked(
    mcp_session: Connect,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    task_actor: Actor,
    project: Project,
    task_secret: str,
) -> None:
    """TRK-95, TRK-135: `parent` в `fields` — поле есть, без него — поля нет.

    Строка совпадает с REST поле в поле. По умолчанию поле приезжает: агент одним
    поиском видит программу каждой задачи (TRK-95#7). Прежнее имя `parents` в `fields` —
    отказ с перечнем, где стоит `parent`.
    """
    program = await make_task(
        db_session, actor=task_actor, project=project, title="программа", description="описание"
    )
    child = await make_task(
        db_session, actor=task_actor, project=project, title="ребёнок", description="описание"
    )
    await links_service.add_link(db_session, program, child, actor=task_actor, kind=LinkKind.PARENT)
    # Ключи и названия читаются до вызовов: сервер MCP фиксирует ту же сессию, и
    # истёкший объект полез бы в базу вне асинхронного контекста.
    named = {"key": program.key, "title": program.title}
    program_key, child_key = program.key, child.key

    fields = ["key", "parent"]
    async with mcp_session(task_secret) as session:
        asked = await call(session, "search_tasks", project=["TRK"], fields=fields, sort=["key"])
        narrow = await call(
            session, "search_tasks", project=["TRK"], fields=["key", "title"], sort=["key"]
        )
        default = await call(session, "search_tasks", project=["TRK"], sort=["key"])
        wrong_name = await refuse(session, "search_tasks", fields=["key", "parents"])

    assert asked["items"] == [
        {"key": program_key, "parent": None},
        {"key": child_key, "parent": named},
    ]
    assert all("parent" not in item for item in narrow["items"])
    assert [item["parent"] for item in default["items"]] == [None, named]
    assert "search_field_unknown" in wrong_name
    assert '"parent"' in wrong_name

    response = await auth_client.get(
        "/api/v1/tasks", params={"project": "TRK", "fields": fields, "sort": "key"}
    )
    assert response.status_code == 200, response.text
    assert asked["items"] == response.json()["data"]


async def test_search_tasks_selects_the_whole_subtree_with_under_and_rest_agrees(
    mcp_session: Connect,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    task_actor: Actor,
    project: Project,
    task_secret: str,
) -> None:
    """TRK-468: `under` — потомки любой глубины, `parent` — одно колено; MCP и REST сходятся.

    Строка языка и структурный аргумент отвечают одинаково, у несуществующего корня — отказ
    `search_value_invalid`, а не пустая страница.
    """
    chain = [
        await make_task(
            db_session, actor=task_actor, project=project, title=name, description="описание"
        )
        for name in ("корень", "ребёнок", "внук", "правнук")
    ]
    for parent, child in pairwise(chain):
        await links_service.add_link(
            db_session, parent, child, actor=task_actor, kind=LinkKind.PARENT
        )
    root, *below = (task.key for task in chain)

    async with mcp_session(task_secret) as session:
        by_argument = await call(
            session, "search_tasks", under=[root], fields=["key"], sort=["key"]
        )
        by_query = await call(
            session, "search_tasks", query=f"under: {root}", fields=["key"], sort=["key"]
        )
        children = await call(session, "search_tasks", parent=[root], fields=["key"], sort=["key"])
        missing = await refuse(session, "search_tasks", under=["TRK-404"])

    assert [item["key"] for item in by_argument["items"]] == below
    assert by_query == by_argument
    assert [item["key"] for item in children["items"]] == below[:1]
    assert "search_value_invalid" in missing

    response = await auth_client.get(
        "/api/v1/tasks", params={"under": root, "fields": "key", "sort": "key"}
    )
    assert response.status_code == 200, response.text
    assert by_argument["items"] == response.json()["data"]


async def test_get_task_shows_the_goal_of_the_parent_and_rest_agrees(
    mcp_session: Connect,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    task_actor: Actor,
    project: Project,
    task_secret: str,
) -> None:
    """TRK-468: у `parent` в карточке ребёнка есть `goal` и `goal_truncated`, у корня его нет.

    Пакет сверяется со своей схемой из `tools/list` и с REST поле в поле — в том числе на
    цели длиннее потолка: обрезка одна на оба канала.
    """
    long_goal = "в" * (PARENT_GOAL_LIMIT + 10)
    root = await make_task(
        db_session,
        actor=task_actor,
        project=project,
        title="корень",
        description="описание",
        goal=long_goal,
    )
    child = await make_task(
        db_session, actor=task_actor, project=project, title="ребёнок", description="описание"
    )
    await links_service.add_link(db_session, root, child, actor=task_actor, kind=LinkKind.PARENT)
    root_key, child_key = root.key, child.key

    async with mcp_session(task_secret) as session:
        declared = {tool.name: tool.output_schema for tool in (await session.list_tools()).tools}
        from_child = await call(session, "get_task", key=child_key)
        from_root = await call(session, "get_task", key=root_key)

    jsonschema.validate(from_child, declared["get_task"])
    assert from_root["parent"] is None
    assert from_child["parent"] == {"key": root_key, "title": "корень", "status": "backlog"}
    assert from_root["relations"]["child_count"] == 1

    # REST по-прежнему отдаёт родителя с целью, обрезанной одним потолком (TRK-468): цель
    # читателю MCP даёт `get_task` самого родителя.
    response = await auth_client.get(f"/api/v1/tasks/{child_key}")
    assert response.status_code == 200, response.text
    rest = response.json()["data"]
    assert rest["parent"]["goal"] == "в" * PARENT_GOAL_LIMIT
    assert rest["parent"]["goal_truncated"] is True
    assert without_targets(from_child) == package_as_mcp(rest)


async def test_search_tasks_clips_a_long_text_and_says_so(
    mcp_session: Connect,
    db_session: AsyncSession,
    task_actor: Actor,
    task: Task,
    task_secret: str,
) -> None:
    """Обрезка объявлена рядом со значением: полный текст — один вызов `get_task`."""
    long_goal = "ц" * 5000
    await tasks_service.update_task(
        db_session, task, actor=task_actor, changes=tasks_service.TaskChanges(goal=long_goal)
    )

    async with mcp_session(task_secret) as session:
        found = await call(session, "search_tasks", project=["TRK"], fields=["goal"])
        whole = await call(session, "get_task", key=task.key)

    item = found["items"][0]
    assert len(item["goal"]) == TASK_GOAL.hard
    assert "goal_truncated" not in item
    assert item["goal_length"] == 5000
    assert whole["task"]["goal"] == long_goal


def _fields_description() -> str:
    """Описание аргумента `fields`, как его увидит модель, — из самого объявления."""
    return str(FieldsArg.__metadata__[0].description)


async def test_search_tasks_returns_the_sections_it_was_asked_for(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Обзорная проверка 1 задачи 38: разделы просят по имени, как `title` и `status`.

    Отдавать их поиск умел и раньше, но узнать об этом можно было только удачной
    догадкой: описание перечисляло поля карточки и о разделах молчало. Тест держит обе
    половины сразу — что разделы приезжают и что описание их называет; иначе возможность
    снова станет фольклором.
    """
    described = _fields_description()

    async with mcp_session(task_secret) as session:
        found = await call(
            session, "search_tasks", project=["TRK"], fields=["key", "checks", "goal"]
        )

    assert found["items"] == [{"key": task.key, "goal": task.goal, "checks": task.checks}]
    for section in ("goal", "context", "constraints", "output", "checks"):
        assert f"`{section}`" in described, f"раздел {section} не назван в описании `fields`"


async def test_an_unknown_field_name_is_refused_with_the_allowed_ones(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Обзорная проверка 2 задачи 38: отказ называет и промах, и весь допустимый набор.

    Отказ — динамический факт вызова: что прислали и что подошло бы. Перечень в нём тот
    же и в том же порядке, что в описании аргумента, — иначе агент решил бы, что домен
    зависит от вызова, и стал бы выяснять его перебором.
    """
    async with mcp_session(task_secret) as session:
        text = await refuse(session, "search_tasks", project=["TRK"], fields=["key", "чеклист"])

    assert "search_field_unknown" in text
    assert '"field": "чеклист"' in text
    assert '"reason": "not_selectable"' in text
    for name in selectable_names():
        assert f'"{name}"' in text, f"допустимое имя {name} не названо в отказе"


def test_the_fields_description_names_the_whole_domain_and_stays_short() -> None:
    """Домен `fields` берётся из контракта, а не добывается заведомо сломанным вызовом.

    Перечни собраны из домена и потому совпадают с `details.allowed` отказа буквой в
    букву. Проверяется не только их наличие, но и объём слов вокруг: описание
    `search_tasks` — самое длинное в установке, и каждая его строка оплачена контекстом
    каждой сессии. Двух строк прозы хватает, чтобы сказать про ключ, пустой список и
    признаки; на примеры применения и советы, когда это пригодится, места нет.
    """
    described = _fields_description()
    listed = ", ".join(f"`{name}`" for name in selectable_names())
    features = ", ".join(f"`{name}`" for name in feature_names())

    assert listed in described, "домен значений не назван целиком"
    assert features in described, "признаки, которые приносит `features`, не названы"
    # Признаки описаны тем же перечнем, каким приезжают: разойтись им негде.
    assert feature_names() == list(FeaturesView.model_fields)

    prose = len(described) - len(listed) - len(features)
    assert prose <= 200, f"вокруг имён {prose} символов слов — это больше двух строк"


# --- Изменение задачи -----------------------------------------------------------------


async def test_update_task_touches_only_what_was_passed(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Обзорная проверка 5: теги не трогают исполнителя, а `null` его снимает.

    Состояние читается `get_task` после каждой правки, а не её ответом: изменяющий
    инструмент отвечает коротко (TRK-12), карточки в его ответе больше нет. Проверка от
    этого не ослабла — она смотрит на то же самое там, где оно теперь живёт, и по-прежнему
    ловит промежуточное состояние, а не только итог.
    """
    async with mcp_session(task_secret) as session:

        async def card() -> dict[str, Any]:
            return (await call(session, "get_task", key=task.key))["task"]

        assigned = await call(
            session, "update_task", key=task.key, changes={"assignee": "release_bot"}
        )
        after_assign = await card()
        raised = await call(session, "update_task", key=task.key, changes={"priority": "high"})
        after_raise = await card()
        cleared = await call(session, "update_task", key=task.key, changes={"assignee": None})
        after_clear = await card()

    # Каждая правка что-то подшила: пустой `entries` означал бы «прислано то, что уже
    # стоит», и тогда проверка ниже прошла бы по чужой причине.
    assert assigned["entries"] and raised["entries"] and cleared["entries"]
    assert after_assign["assignee"] == "release_bot"
    assert after_raise["assignee"] == "release_bot", "правка приоритета сняла исполнителя"
    assert after_raise["priority"] == "high"
    assert after_clear["assignee"] is None
    assert after_clear["priority"] == "high", "снятие исполнителя вернуло приоритет"


async def test_the_short_answer_carries_enough_for_the_next_move(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Обзорная проверка 3 TRK-12: версии из короткого ответа хватает на следующий ход.

    Это и есть граница урезания. Ответ изменяющего инструмента лишился карточки, но
    обязан оставить то, чего агент не мог знать заранее: новую версию, новый статус и
    номера подшитых записей. Версия проверяется делом, а не наличием поля: полученная
    из `transition`, она уходит в `update_task` следующим вызовом и не должна дать
    `version_conflict` — иначе экономия обернулась бы лишним `get_task` после каждого
    перехода, ровно тем, что задача убирала.
    """
    key = open_task.key
    async with mcp_session(task_secret) as session:
        moved = await call(session, "transition", key=key, to="in_progress")
        updated = await call(
            session, "update_task", key=key, changes={"priority": "high"}, version=moved["version"]
        )
        card = (await call(session, "get_task", key=key))["task"]

    assert moved["key"] == key
    assert moved["status"] == "in_progress"
    # Переход всегда что-то меняет, поэтому запись ровно одна — подшитая `status_changed`.
    assert len(moved["entries"]) == 1
    # Карточки в ответе больше нет: это и есть снятое поведение.
    assert set(moved) == {"key", "status", "version", "entries", "parent_entry"}
    # `transition` не трогает чужих дел: поле стоит только у `create_task` с `parent`.
    assert moved["parent_entry"] is None

    assert updated["version"] == moved["version"] + 1
    assert updated["entries"] == [moved["entries"][0] + 1]
    assert card["priority"] == "high"


async def test_an_update_that_changes_nothing_files_nothing(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Пустой `entries` — законный ответ, и по нему агент отличает «уже так было».

    Отдельного признака рядом нет намеренно (`app/mcp/tools/tasks/views.py`, `mutation`):
    два способа узнать один факт разошлись бы при первой же правке. Значит пустой список обязан
    приходить именно тогда, когда версия не выросла, — это и проверяется.
    """
    async with mcp_session(task_secret) as session:
        first = await call(session, "update_task", key=task.key, changes={"priority": "high"})
        again = await call(session, "update_task", key=task.key, changes={"priority": "high"})

    assert first["entries"]
    assert again["entries"] == []
    assert again["version"] == first["version"], "версия выросла на правке, ничего не изменившей"


#: Раздел задачи, похожей на настоящую. Разделы боевых задач проекта `TRK` — это абзацы
#: по несколько сотен символов каждый, и именно они дают тот множитель, ради которого
#: задача затевалась. Задача из фикстуры их не имеет: её разделы в одну строку, и на ней
#: замер показал бы восьмикратную разницу вместо настоящей — то есть соврал бы в меньшую
#: сторону про боевой случай.
REALISTIC_SECTION = (
    "Ответы собираются в `app/mcp/views.py`; сами инструменты — `app/mcp/tools/tasks.py` "
    "и `app/mcp/tools/links.py`. Там же в шапке уже записано правило, которое эта задача "
    "продолжает: справочные представления короче реестровых, потому что агенту нужен "
    "контекст, не строка таблицы. Пакет преемника остаётся полным: это вход в задачу."
)

#: Потолок короткого ответа. Он не зависит от карточки вовсе: четыре поля, из которых
#: растёт только список номеров записей, и то на единицы байт. Число с запасом.
SHORT_ANSWER_CEILING = 256


async def test_the_short_answer_is_an_order_of_magnitude_smaller(
    mcp_session: Connect, task_secret: str, project: Project, db_session: AsyncSession, task: Task
) -> None:
    """Обзорная проверка 2 TRK-12: ответ перехода короче прежнего больше чем в десять раз.

    Меряется тем же текстом, который уезжает в контекст агента: `tool_text` — это ровно
    то, что он получает. Прежний ответ восстанавливается не по памяти: он был
    `views.task`, а это в точности раздел `task` пакета преемника, и его отдаёт тот же
    `get_task` тем же сериализатором. Обе величины сняты с одной задачи в один момент.

    Проверяются два разных утверждения, и второе важнее первого:

    - десятикратность — на задаче с разделами такой длины, какая бывает у настоящих;
    - **независимость** короткого ответа от карточки — на любой. Это и есть снятое
      свойство: раньше цена перехода росла вместе с задачей, теперь она постоянна, и
      никакая правка разделов её не поднимет.

    Дело набивается двадцатью записями, как требует проверка. На размер ответа они не
    влияют и не влияли: он от длины дела не зависел никогда (`TRK-12#5`).
    """
    actor = Actor(author=task.created_by)
    big = await make_task(
        db_session,
        actor=actor,
        project=project,
        title="Разделы длиной, будто из боевого проекта",
        description=REALISTIC_SECTION,
        goal=REALISTIC_SECTION,
        context=REALISTIC_SECTION,
        constraints=REALISTIC_SECTION,
        output=REALISTIC_SECTION,
        checks=[REALISTIC_SECTION, REALISTIC_SECTION],
        assignee=actor.author.signature,
    )
    await tasks_service.transition_task(db_session, big, actor=actor, to="open")
    for number in range(20):
        await case_service.add_entry(
            db_session, big, actor=actor, type=EntryType.NOTE, title=f"Запись {number}"
        )
    await db_session.commit()

    async with mcp_session(task_secret) as session:
        package = await call(session, "get_task", key=big.key)
        assert len(package["last_entries"]) == 5, "проверка требует дела не меньше пяти записей"
        moved = await session.call_tool("transition", {"key": big.key, "to": "in_progress"})
        # Задача из фикстуры: карточка на порядок меньше, ответ обязан быть тем же.
        small = await session.call_tool("transition", {"key": task.key, "to": "open"})

    before = len(json.dumps(package["task"], ensure_ascii=False, default=str))
    after = len(tool_text(moved))

    assert after * 10 < before, f"было {before} Б, стало {after} Б — меньше десяти раз"
    assert after < SHORT_ANSWER_CEILING
    assert len(tool_text(small)) < SHORT_ANSWER_CEILING, (
        "короткий ответ вырос вслед за длиной карточки"
    )


async def test_update_task_refuses_a_stale_version(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Устаревшая версия — отказ, а не тихая перезапись чужого изменения."""
    async with mcp_session(task_secret) as session:
        failure = await refuse(
            session, "update_task", key=task.key, changes={"priority": "high"}, version=99
        )

    assert "version_conflict" in failure


async def test_a_section_cannot_be_edited_outside_backlog(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Разделы неизменяемы от `open` и дальше: чтобы поправить, задача идёт в `backlog`."""
    async with mcp_session(task_secret) as session:
        failure = await refuse(
            session, "update_task", key=open_task.key, changes={"goal": "Другая цель"}
        )

    assert "task_field_locked" in failure


async def test_transition_walks_the_table_and_explains_a_refusal(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Выход из `in_progress` требует сводки — последняя защита от вежливого ухода."""
    key = open_task.key
    async with mcp_session(task_secret) as session:
        taken = await call(session, "transition", key=key, to="in_progress")
        failure = await refuse(session, "transition", key=key, to="open", reason="Нужны уточнения")
        await call(
            session,
            "add_summary",
            key=key,
            done="Сделал",
            remaining="Ничего",
            blockers="Ничего",
            next_step="Проверить",
        )
        moved = await call(session, "transition", key=key, to="open", reason="Нужны уточнения")
        forbidden = await refuse(session, "transition", key=key, to="review")

    assert taken["status"] == "in_progress"
    assert "summary_required" in failure
    assert moved["status"] == "open"
    # Статуса `review` нет вовсе: аргумент не проходит разбор, и отказ перечисляет
    # допустимые значения — по ним видно, какой ход вообще существует.
    assert all(
        f"'{status}'" in forbidden
        for status in ("backlog", "open", "in_progress", "done", "cancelled")
    )


async def test_a_step_back_without_a_reason_is_refused(
    mcp_session: Connect, task_secret: str, open_task: Task
) -> None:
    """Шаг назад обязан объясниться: причина уезжает в дело записью `status_changed`."""
    key = open_task.key
    async with mcp_session(task_secret) as session:
        failure = await refuse(session, "transition", key=key, to="backlog")
        moved = await call(session, "transition", key=key, to="backlog", reason="Нужны уточнения")
        entries = await call(session, "read_entries", key=key, types=["status_changed"])

    assert "transition_reason_required" in failure
    assert moved["status"] == "backlog"
    assert entries["items"][-1]["payload"]["reason"] == "Нужны уточнения"


# --- Создание задачи ------------------------------------------------------------------


async def test_create_task_is_born_in_backlog_with_its_parent(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Декомпозиция одним вызовом: ребёнок рождается со ссылкой на родителя."""
    parent_key = task.key
    async with mcp_session(task_secret) as session:
        child = await call(
            session,
            "create_task",
            project="trk",
            area="TRK/core",
            title="Выдать номера проектам",
            description="Счётчик номеров живёт в проекте",
            sections={
                "goal": "Номера не переиспользуются",
                "context": "Счётчик в `projects`",
                "constraints": "Схему не менять",
                "output": "Тест на счётчик",
                "checks": ["Два создания подряд дают разные номера"],
            },
            parent=parent_key,
        )
        package = await call(session, "get_task", key=child["key"])
        parent_package = await call(session, "get_task", key=parent_key)

    # Ответ короткий, и карточки в нём нет: всё, что в ней было бы, вызывающий прислал
    # сам. Остаётся то, чего он знать не мог, — ключ выдал трекер.
    assert set(child) == {"key", "status", "version", "entries", "parent_entry"}
    assert child["status"] == "backlog"
    assert child["version"] == 1

    # Обзорная проверка 3: записей у этого вызова две — заведение и связь, — и короткий
    # ответ называет обе. Назвать одну значило бы соврать про то, чем вызов кончился.
    assert child["entries"] == [1, 2]
    assert [item["no"] for item in package["last_entries"]] == child["entries"]
    assert [item["type"] for item in package["last_entries"]] == ["created", "link_added"]

    # `link_added` подшивается и в дело родителя (TRK-143): фикстура `task` заводит его
    # напрямую сценарием, минуя MCP, и в его деле до этого вызова стояла ровно одна
    # запись — `created`, `no=1`. Родительский `link_added` поэтому обязан лечь вторым.
    assert child["parent_entry"] == 2
    assert [item["no"] for item in parent_package["last_entries"]] == [1, child["parent_entry"]]
    assert parent_package["last_entries"][-1]["type"] == "link_added"
    assert parent_package["last_entries"][-1]["target"]["key"] == child["key"]

    # Обзорная проверка 2: ключ из короткого ответа сразу адресует задачу — `get_task`
    # выше вызван именно им, без промежуточного поиска.
    assert package["task"]["key"] == child["key"]

    # Родитель — поле карточки (TRK-135), дети и остальные связи — числом (TRK-859): у
    # ребёнка `parent` называет программу, у программы `child_count` считает ребёнка.
    assert package["parent"]["key"] == parent_key
    assert package["relations"]["child_count"] == 0
    assert parent_package["relations"]["child_count"] == 1
    assert parent_package["parent"] is None
    assert not {"children", "links"} & set(package)


async def test_a_child_born_with_a_parent_takes_no_second_one(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Родитель один, детей много (TRK-135): `create_task(parent=)` даёт первого, второй —
    отказ `task_has_parent` с любой стороны `link`, и связей у ребёнка не прибавляется.
    """
    sections = {
        "goal": "цель",
        "context": "контекст",
        "constraints": "ограничения",
        "output": "выход",
        "checks": ["проверка"],
    }
    async with mcp_session(task_secret) as session:
        other = await call(
            session,
            "create_task",
            project="trk",
            area="TRK/core",
            title="Вторая программа",
            description="д",
        )
        children = [
            await call(
                session,
                "create_task",
                project="trk",
                area="TRK/core",
                title=f"Часть {n}",
                description="д",
                sections=sections,
                parent=task.key,
            )
            for n in range(2)
        ]
        child = children[0]["key"]
        from_parent = await refuse(session, "link", key=other["key"], kind="parent", other=child)
        from_child = await refuse(session, "link", key=child, kind="child", other=other["key"])
        package = await call(session, "get_task", key=child)
        program = await call(session, "get_task", key=task.key)

    for text in (from_parent, from_child):
        assert "task_has_parent" in text
        assert task.key in text
    assert package["parent"]["key"] == task.key
    assert program["relations"]["child_count"] == len(children)


async def test_a_repeated_create_task_answers_with_the_first_task(
    mcp_session: Connect, task_secret: str, project: Project
) -> None:
    """Агент упал и повторил вызов: второй задачи не появляется, номер не тратится."""
    del project
    key = str(uuid.uuid4())
    arguments: dict[str, Any] = {
        "project": "TRK",
        "area": "TRK/core",
        "title": "Починить выдачу ключей",
        "description": "Ключ сгорает",
        "idempotency_key": key,
    }

    async with mcp_session(task_secret) as session:
        first = await call(session, "create_task", **arguments)
        again = await call(session, "create_task", **arguments)
        conflict = await refuse(session, "create_task", **{**arguments, "title": "Совсем другое"})
        found = await call(session, "search_tasks", project=["TRK"])

    assert first == again
    assert "idempotency_key_reused" in conflict
    assert [item["key"] for item in found["items"]].count(first["key"]) == 1
    # Ответ короткий уже здесь: повтор отдаёт ровно то, что ушло в первый раз.
    assert set(first) == {"key", "status", "version", "entries", "parent_entry"}
    assert first["parent_entry"] is None


# --- Дело -----------------------------------------------------------------------------


async def test_add_summary_names_the_empty_part(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Обзорная проверка 4: пустая часть сводки отвергается с именем поля.

    Именно с именем: по нему агент чинит вызов с первой попытки, а не подбором.
    """
    async with mcp_session(task_secret) as session:
        failure = await refuse(
            session,
            "add_summary",
            key=task.key,
            done="Сделал",
            remaining="Осталось",
            blockers="",
            next_step="Дальше",
        )

    assert "entry_fields_invalid" in failure
    assert '"field": "blockers"' in failure
    assert '"reason": "required"' in failure


async def test_a_summary_takes_its_title_from_what_was_done(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Заголовок сводки не принимается: опись и содержание не должны расходиться.

    Источник — `done`: строка описи говорит о случившемся (TRK-34). Следующий шаг здесь
    непустой и другой, поэтому возврат источника к нему тест не пропустит.

    Собранный заголовок приходит прямо в ответе, а части сводки — нет (TRK-35): их
    читает `read_entries`, и он же показывает, что подшито ровно присланное.
    """
    async with mcp_session(task_secret) as session:
        summary = await call(
            session,
            "add_summary",
            key=task.key,
            done="\n".join(DONE_LINES),
            remaining="Дописать",
            blockers="Ничего",
            next_step="Перенести вызов последним шагом",
        )
        stored = await call(session, "read_entries", key=task.key, nos=[summary["no"]])

    assert summary["title"] == DONE_LINES[0]
    payload = stored["items"][0]["payload"]
    assert summary["title"] != payload["next_step"]
    assert payload["blockers"] == "Ничего"
    assert payload["done"] == "\n".join(DONE_LINES)


async def test_filing_an_entry_returns_only_what_the_agent_did_not_send(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Обзорная проверка 5 TRK-35: ответ подшивки короткий, а тело отдаёт `read_entries`.

    Проверяется в паре, потому что осмысленны эти два факта только вместе: убрать из
    ответа тело можно, лишь если взять его есть где. Заголовок здесь прислал агент, и в
    ответе он тот же — заголовок записи, каким он лёг в дело (TRK-702).
    """
    line = "Вызов `next_task_number` стоит первым и тратит номер на отказе"
    body = "\n".join([line] * 20)
    async with mcp_session(task_secret) as session:
        filed = await call(
            session,
            "add_entry",
            key=task.key,
            type="finding",
            title="Номер выдаётся до валидации",
            body=body,
            refs=[task.key],
        )
        stored = await call(session, "read_entries", key=task.key, nos=[filed["no"]])

    assert set(filed) == APPENDED_FIELDS
    assert filed["title"] == "Номер выдаётся до валидации"
    assert filed["task_key"] == task.key
    assert filed["author"] == {"kind": "human", "signature": "owner"}
    assert body not in json.dumps(filed, ensure_ascii=False)

    entry = stored["items"][0]
    assert entry["body"] == body
    assert entry["title"] == "Номер выдаётся до валидации"
    assert entry["refs"] == [{"ref": task.key, "title": task.title}]


async def test_the_short_answer_carries_the_next_move(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Обзорная проверка 3 TRK-35: `no` адресует ответ, `seq` продолжает ленту.

    Оба хода делаются **из самого ответа**, без промежуточного чтения: иначе экономия
    была бы мнимой — вместо возвращённой записи агент платил бы за `get_task`.
    """
    async with mcp_session(task_secret) as session:
        question = await call(
            session,
            "ask",
            key=task.key,
            addressees=["owner"],
            title="Какой ключ канонический?",
        )
        address = question["discussion"]
        answered = await call(
            session, "answer", key=address, question_no=question["no"], body="Верхний"
        )
        # Лента по задаче несёт и записи её обсуждений: ждущий ответа агент видит его.
        # После вопроса в ленте ещё и привязка задачи того же вызова — отбор по типу.
        tail = await call(
            session, "wait_journal", after=question["seq"], task=task.key, types=["answer"]
        )

    assert question["title"] == "Какой ключ канонический?"
    assert answered["title"] == f"Answer to {address}#{question['no']}"
    assert [item["no"] for item in tail["items"]] == [answered["no"]]
    assert tail["items"][0]["body"] == "Верхний"


async def test_a_repeated_filing_answers_with_the_first_entry(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Обзорная проверка 4 TRK-35: повтор отдаёт тот же короткий ответ и одну запись.

    Ответ лежит в ключе повтора сутки (`KEY_TTL`), поэтому форму ответа тест сверяет и
    на повторе: сохранено должно быть короткое, а не запись целиком.
    """
    # Ключ задачи снят с модели заранее: отказ по чужому отпечатку откатывает
    # транзакцию, после чего чтение поля ORM ушло бы в базу мимо цикла событий.
    key = task.key
    arguments: dict[str, Any] = {
        "key": key,
        "done": "Разобрался, где сгорает номер",
        "remaining": "Перенести вызов",
        "blockers": "Ничего",
        "next_step": "Перенести вызов последним шагом",
        "idempotency_key": str(uuid.uuid4()),
    }

    async with mcp_session(task_secret) as session:
        first = await call(session, "add_summary", **arguments)
        again = await call(session, "add_summary", **arguments)
        conflict = await refuse(session, "add_summary", **{**arguments, "done": "Совсем другое"})
        filed = await call(session, "read_entries", key=key, types=["summary"])

    assert first == again
    assert set(again) == APPENDED_FIELDS
    assert "idempotency_key_reused" in conflict
    assert [item["no"] for item in filed["items"]] == [first["no"]]


async def test_add_entry_refuses_a_service_type(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Служебную запись подшивает трекер: принять её снаружи значило бы подделать историю."""
    async with mcp_session(task_secret) as session:
        result = await session.call_tool(
            "add_entry", {"key": task.key, "type": "status_changed", "title": "Подделка"}
        )

    assert result.is_error, tool_text(result)


async def test_a_question_is_open_until_it_is_answered(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Вопрос — не отдельная сущность, а запись дела без ответа с её номером."""
    async with mcp_session(task_secret) as session:
        participants = await call(session, "list_participants")
        question = await call(
            session,
            "ask",
            key=task.key,
            addressees=["owner"],
            title="Какой ключ канонический?",
            body="Верхний или нижний регистр",
        )
        asked = await call(session, "get_task", key=task.key)
        await call(
            session,
            "answer",
            key=question["discussion"],
            question_no=question["no"],
            body="Верхний",
        )
        answered = await call(session, "get_task", key=task.key)

    assert [item["name"] for item in participants["items"]] == ["owner"]
    assert asked["features"]["open_blocking_questions"] == 1
    # Вопрос не в деле задачи, а в её обсуждении (TRK-671): `questions` — прежние вопросы.
    assert "questions" not in asked and "discussions" not in asked
    assert asked["discussion_count"] == 1
    assert answered["features"]["open_questions"] == 0
    assert answered["features"]["open_blocking_questions"] == 0


async def test_answer_declares_the_outcome_and_the_replacing_question(
    mcp_session: Connect, task_secret: str
) -> None:
    """Проверка 2 TRK-552: схема `answer` в `tools/list` называет три исхода и замену."""
    async with mcp_session(task_secret) as session:
        listed = {tool.name: tool for tool in (await session.list_tools()).tools}

    properties = listed["answer"].input_schema["properties"]
    assert properties["outcome"]["enum"] == ["answered", "withdrawn", "replaced"]
    assert properties["outcome"]["default"] == "answered"
    assert "replaced_by" in properties
    assert set(listed["answer"].input_schema.get("required", [])) == {"key", "question_no"}


async def test_a_withdrawn_question_leaves_the_package_and_stays_in_the_case(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Проверка 2 TRK-552 настоящим вызовом, с TRK-671 — в деле обсуждения: снятие и
    замена, пакет задачи и дело обсуждения по адресу."""
    key = task.key

    async with mcp_session(task_secret) as session:
        dropped = await call(
            session, "ask", key=key, addressees=["owner"], title="Нужен ли старый эндпоинт?"
        )
        address = dropped["discussion"]

        async def ask(title: str) -> dict[str, Any]:
            return await call(session, "ask", key=address, addressees=["owner"], title=title)

        stale = await ask("Какой ключ канонический?")
        fresh = await ask("Верхний регистр годится?")
        withdrawn = await call(
            session,
            "answer",
            key=address,
            question_no=dropped["no"],
            outcome="withdrawn",
            body="Эндпоинт удалён в соседней задаче",
        )
        replaced = await call(
            session,
            "answer",
            key=address,
            question_no=stale["no"],
            outcome="replaced",
            replaced_by=fresh["no"],
            body="Спрашиваю короче: один вариант",
        )
        package = await call(session, "get_task", key=key)
        case = await call(
            session,
            "read_project_entries",
            key=address,
            nos=[dropped["no"], withdrawn["no"], replaced["no"]],
        )
        twice = await refuse(
            session,
            "answer",
            key=address,
            question_no=stale["no"],
            outcome="withdrawn",
            body="Ещё",
        )

    assert withdrawn["title"] == f"Answer to {address}#{dropped['no']}: withdrawn"
    assert (
        replaced["title"]
        == f"Answer to {address}#{stale['no']}: replaced by {address}#{fresh['no']}"
    )
    assert package["discussion_count"] == 1
    assert package["features"]["open_questions"] == 1
    assert package["features"]["open_blocking_questions"] == 1
    assert [(item["no"], item["type"]) for item in case["items"]] == [
        (dropped["no"], "question"),
        (withdrawn["no"], "answer"),
        (replaced["no"], "answer"),
    ]
    assert {item["discussion"] for item in case["items"]} == {address}
    assert [item["payload"] for item in case["items"][1:]] == [
        {
            "question_no": dropped["no"],
            "outcome": "withdrawn",
            "replaced_by": None,
            "relayed_from": None,
            "choice": None,
        },
        {
            "question_no": stale["no"],
            "outcome": "replaced",
            "replaced_by": fresh["no"],
            "relayed_from": None,
            "choice": None,
        },
    ]
    assert "entry_fields_invalid" in twice
    assert "already_answered" in twice


async def test_an_answer_filed_before_outcomes_reads_the_same_through_mcp_and_rest(
    mcp_session: Connect,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    task_secret: str,
    task: Task,
) -> None:
    """TRK-563: ответ с нагрузкой `{question_no}` читают одинаково и агент, и человек.

    Старую запись подшиваем прямо в базу: через инструмент её не получить, а читать её
    будут именно так. Рядом — ответ, поданный через настоящий вызов, чтобы сверка
    охватывала оба поколения нагрузки, а не только прежнее.
    """
    key, task_id, created_by = task.key, task.id, created_by_columns(task.created_by)
    # Вопросы — прежние, из дела задачи: новых там нет с TRK-671, а ответы на прежние
    # инструмент `answer` по ключу задачи по-прежнему подшивает.
    old_question = {"no": (await legacy_question(db_session, key, title="Какой ключ?")).no}
    new_question = {"no": (await legacy_question(db_session, key, title="Верхний регистр?")).no}

    repository = EntryRepository(db_session)
    old_no = await repository.allocate_no(task_id)
    await repository.add(
        Entry(
            task_id=task_id,
            no=old_no,
            type=EntryType.ANSWER,
            title=f"Answer to {key}#{old_question['no']}",
            body="Верхний",
            payload={"question_no": old_question["no"]},
            **created_by,
        )
    )
    await db_session.flush()

    async with mcp_session(task_secret) as session:
        current = await call(
            session, "answer", key=key, question_no=new_question["no"], body="Годится"
        )
        from_mcp = await call(session, "read_entries", key=key, nos=[old_no, current["no"]])
        package = await call(session, "get_task", key=key)

    from_rest = []
    for no in (old_no, current["no"]):
        response = await auth_client.get(f"/api/v1/tasks/{key}/entries/{no}")
        assert response.status_code == 200, response.text
        from_rest.append(response.json()["data"])

    assert [item["no"] for item in from_mcp["items"]] == [old_no, current["no"]]
    assert [item["payload"] for item in from_mcp["items"]] == [
        item["payload"] for item in from_rest
    ]
    assert from_mcp["items"][0]["payload"] == {
        "question_no": old_question["no"],
        "outcome": "answered",
        "replaced_by": None,
        "relayed_from": None,
        "choice": None,
    }
    assert from_mcp["items"][1]["payload"] == {
        "question_no": new_question["no"],
        "outcome": "answered",
        "replaced_by": None,
        "relayed_from": None,
        "choice": None,
    }
    # Все три двери сходятся на одном исходе: он назван в нагрузке записи-ответа выше.
    assert package["features"]["open_questions"] == 0


# TRK-565: полезная нагрузка каждого типа, у которого модель чтения REST имеет умолчание, в
# том виде, в каком её подшивал трекер. Старая запись — это запись без ключа, у которого
# в модели чтения стоит `default`: REST дописал бы его, MCP отдал бы как лежит.
_OLD_SHAPE_PAYLOADS: list[tuple[EntryType, dict[str, Any]]] = [
    (EntryType.DECISION, {}),
    (EntryType.DECISION, {"supersedes": []}),
    (EntryType.FINDING, {"draft_for": "TRK/mcp"}),
    (EntryType.RESOLUTION, {"remark_no": 1, "outcome": "fixed", "task": None}),
    (EntryType.STATUS_CHANGED, {"from": "backlog", "to": "open", "reason": None}),
    (EntryType.SECTION_CHANGED, {"field": "goal", "before": "a", "after": "b"}),
    (
        EntryType.SECTION_CHANGED,
        {"field": "checks", "check_no": 1, "before": "a", "after": "b"},
    ),
    (EntryType.FIELD_CHANGED, {"field": "priority", "before": "low", "after": "high"}),
    (EntryType.ASSIGNEE_CHANGED, {"before": None, "after": "claude"}),
    (EntryType.LINK_ADDED, {"kind": "relates", "other": "TRK-7"}),
    (EntryType.REMARK, {}),
    (EntryType.ACCEPTANCE, {}),
]


@pytest.mark.parametrize(("entry_type", "payload"), _OLD_SHAPE_PAYLOADS)
def test_both_doors_read_a_task_entry_payload_alike(
    entry_type: EntryType, payload: dict[str, Any]
) -> None:
    """TRK-565: нагрузка читается одним правилом и в REST (`entry_read`), и в MCP (`entry`)."""
    from app.api.schemas.entries import entry_read
    from app.mcp.tools.case.views import entry as mcp_entry

    row = Entry(
        id=uuid.uuid4(),
        seq=1,
        no=1,
        type=entry_type,
        title="t",
        body="",
        payload=payload,
        refs=[],
        created_at=datetime.now(UTC),
        created_by_kind=AuthorKind.AGENT,
        created_by_signature="claude",
        action_id=None,
    )
    rest = entry_read(row, task_key="TRK-1").model_dump(mode="json", by_alias=True)["payload"]
    mcp = mcp_entry(row, task_key="TRK-1").model_dump(mode="json")["payload"]

    assert rest == mcp


@pytest.mark.parametrize(
    ("entry_type", "payload"),
    [
        (EntryType.DECISION, {}),
        (EntryType.SECTION_CHANGED, {"field": "goal", "before": "a", "after": "b"}),
    ],
)
async def test_an_old_entry_reads_the_same_through_mcp_and_rest(
    mcp_session: Connect,
    auth_client: AsyncClient,
    db_session: AsyncSession,
    task_secret: str,
    task: Task,
    entry_type: EntryType,
    payload: dict[str, Any],
) -> None:
    """TRK-565: решение без `supersedes` и правка раздела без `check_no` — через обе двери."""
    key, created_by = task.key, created_by_columns(task.created_by)
    repository = EntryRepository(db_session)
    no = await repository.allocate_no(task.id)
    await repository.add(
        Entry(
            task_id=task.id,
            no=no,
            type=entry_type,
            title="Старая запись",
            body="",
            payload=payload,
            **created_by,
        )
    )
    await db_session.flush()

    async with mcp_session(task_secret) as session:
        from_mcp = await call(session, "read_entries", key=key, nos=[no])
    response = await auth_client.get(f"/api/v1/tasks/{key}/entries/{no}")
    assert response.status_code == 200, response.text

    assert from_mcp["items"][0]["payload"] == response.json()["data"]["payload"]


async def test_asking_an_unknown_participant_is_refused(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Адресовать можно только участника реестра: временного агента адресовать нельзя."""
    async with mcp_session(task_secret) as session:
        failure = await refuse(
            session,
            "ask",
            key=task.key,
            addressees=["nobody"],
            title="Кому это?",
        )

    assert "unknown_participant" in failure


async def test_a_verdict_gates_the_move_to_done(
    mcp_session: Connect, task_secret: str, project: Project
) -> None:
    """Закрытие требует по каждой проверке последний вердикт `passed`.

    Отказ обязан объяснять, **почему** проверка не засчитана: пройденная в нём не
    упоминается вовсе, непройденная приходит с причиной — `no_verdict` или `failed`.

    Вердикт по первой проверке подшит по ходу работы, по второй приезжает в самом
    закрытии: требование смотрит на дело, а не на состав вызова. Провальный вердикт,
    приехавший закрытием, в деле не остаётся — отказ откатывает вызов целиком; провал
    подшивают `add_verdict` по ходу работы, там он и остаётся историей.
    """
    del project
    async with mcp_session(task_secret) as session:
        task = await call(
            session,
            "create_task",
            project="TRK",
            area="TRK/core",
            title="Задача из двух проверок",
            assignee="owner",
            description="Проверки закрываются вердиктами",
            sections={
                "goal": "Цель",
                "context": "Контекст",
                "constraints": "Ограничения",
                "output": "Выход",
                "checks": ["первая", "вторая"],
            },
        )
        key = task["key"]
        await call(session, "transition", key=key, to="open")
        await call(session, "transition", key=key, to="in_progress")
        await call(
            session,
            "add_summary",
            key=key,
            done="Сделал",
            remaining="Прогнать проверки",
            blockers="Ничего",
            next_step="Подшить вердикты",
        )
        await call(
            session,
            "add_verdict",
            key=key,
            check_no=1,
            outcome="passed",
            evidence="Прогон зелёный",
        )
        without_verdict = await refuse(session, "close_task", key=key, summary=CLOSING_SUMMARY)
        failed = await refuse(
            session,
            "close_task",
            key=key,
            summary=CLOSING_SUMMARY,
            verdicts=[{"check_no": 2, "outcome": "failed", "evidence": "Прогон красный"}],
        )
        closed = await call(
            session,
            "close_task",
            key=key,
            summary=CLOSING_SUMMARY,
            verdicts=[{"check_no": 2, "outcome": "passed", "evidence": "Прогон зелёный"}],
        )

    assert "checks_not_passed" in without_verdict
    assert '"checks": [{"check_no": 2, "reason": "no_verdict"}]' in without_verdict
    assert '"check_no": 1' not in without_verdict
    assert '"checks": [{"check_no": 2, "reason": "failed"}]' in failed
    assert closed["status"] == "done"


# --- Закрытие -------------------------------------------------------------------------


@pytest.fixture
async def closing_task(mcp_session: Connect, task_secret: str, project: Project) -> str:
    """Задача с двумя проверками, взятая в работу: остаётся только закрыть.

    Ключ строкой: сессия MCP коммитит на входе, и обращение к полю ORM-объекта после
    этого ушло бы в базу мимо цикла событий (`tests/conftest.py`).
    """
    del project
    async with mcp_session(task_secret) as session:
        created = await call(
            session,
            "create_task",
            project="TRK",
            area="TRK/core",
            title="Задача под закрытие",
            assignee="owner",
            description="Две проверки, артефакт и сводка",
            sections={
                "goal": "Цель",
                "context": "Контекст",
                "constraints": "Ограничения",
                "output": "Выход",
                "checks": ["первая", "вторая"],
            },
        )
        key = str(created["key"])
        await call(session, "transition", key=key, to="open")
        await call(session, "transition", key=key, to="in_progress")
    return key


async def test_closing_files_the_whole_package_in_one_call(
    mcp_session: Connect, task_secret: str, closing_task: str
) -> None:
    """`TRK-32`: артефакт, два вердикта, сводка и переход — один вызов вместо пяти.

    Проверяется и то, что пакет остаётся **пакетом записей**, а не одной склеенной:
    номера в ответе идут подряд и совпадают с описью дела.
    """
    key = closing_task
    async with mcp_session(task_secret) as session:
        closed = await call(
            session,
            "close_task",
            key=key,
            summary=CLOSING_SUMMARY,
            verdicts=[
                {"check_no": 1, "outcome": "passed", "evidence": "Прогон зелёный"},
                {"check_no": 2, "outcome": "passed", "evidence": "Линтер чист"},
            ],
            entries=[
                {"type": "artifact", "title": "Коммит `a1b2c3d`", "body": "Ветка `task/trk-32`"}
            ],
        )
        package = await call(session, "get_task", key=key)

    assert closed["status"] == "done"
    assert set(closed) == {"key", "status", "version", "entries"}
    assert all(set(item) == APPENDED_FIELDS for item in closed["entries"])
    filed = package["last_entries"]
    assert [item["type"] for item in filed] == [
        "artifact",
        "verdict",
        "verdict",
        "summary",
        "status_changed",
    ]
    assert [item["no"] for item in closed["entries"]] == [item["no"] for item in filed]
    assert package["transitions"] == [], "закрытая задача никуда не переводится"


async def test_a_refused_closing_files_nothing_at_all(
    mcp_session: Connect, task_secret: str, closing_task: str
) -> None:
    """`TRK-32`, обзорная проверка 2: частичного закрытия не бывает.

    Вердикт ссылается на проверку, которой в задаче нет. Отказ приходит на нём — то
    есть после того, как артефакт и первый вердикт уже подшиты, — и обязан унести с
    собой всё: и записи, и сводку, и статус. Три вердикта из четырёх и не подшитая
    сводка хуже, чем нетронутое дело: преемник читает такое дело как законченную работу.
    """
    key = closing_task
    async with mcp_session(task_secret) as session:
        before = await call(session, "get_task", key=key)
        failure = await refuse(
            session,
            "close_task",
            key=key,
            summary=CLOSING_SUMMARY,
            verdicts=[
                {"check_no": 1, "outcome": "passed", "evidence": "Прогон зелёный"},
                {"check_no": 7, "outcome": "passed", "evidence": "Такой проверки в задаче нет"},
            ],
            entries=[{"type": "artifact", "title": "Коммит `a1b2c3d`"}],
        )
        after = await call(session, "get_task", key=key)

    assert "entry_fields_invalid" in failure, failure
    assert after["last_entries"] == before["last_entries"], "отказ оставил в деле записи"
    assert after["task"]["status"] == "in_progress"
    assert after["task"]["version"] == before["task"]["version"]


async def test_a_blank_unmeasured_reaches_the_domain_and_files_nothing(
    mcp_session: Connect, task_secret: str, closing_task: str
) -> None:
    """TRK-78: схема инструмента требует часть строкой, но не запрещает пустую.

    Так же, как у остальных частей сводки (`app/mcp/arguments.py`): пустая строка
    обязана дойти до домена и вернуться понятным `entry_fields_invalid` с именем
    поля, а не оборваться на разборе аргументов. Вердикты этого же вызова в деле
    не остаются — отказ на сводке откатывает всё, включая уже поданные вердикты.
    """
    key = closing_task
    async with mcp_session(task_secret) as session:
        before = await call(session, "get_task", key=key)
        failure = await refuse(
            session,
            "close_task",
            key=key,
            summary={**CLOSING_SUMMARY, "unmeasured": ""},
            verdicts=[
                {"check_no": 1, "outcome": "passed", "evidence": "Прогон зелёный"},
                {"check_no": 2, "outcome": "passed", "evidence": "Линтер чист"},
            ],
        )
        after = await call(session, "get_task", key=key)

    assert "entry_fields_invalid" in failure, failure
    assert '"field": "unmeasured"' in failure, failure
    assert after["last_entries"] == before["last_entries"], "отказ оставил в деле записи"
    assert after["task"]["status"] == "in_progress"


async def test_a_status_move_does_not_close_a_task(
    mcp_session: Connect, task_secret: str, closing_task: str
) -> None:
    """`TRK-32`, обзорная проверка 3: снятый путь закрытия отвечает отказом, а не работой."""
    key = closing_task
    async with mcp_session(task_secret) as session:
        failure = await refuse(session, "transition", key=key, to="done")
        package = await call(session, "get_task", key=key)

    assert "closing_not_a_transition" in failure, failure
    assert package["task"]["status"] == "in_progress"


async def test_closing_without_a_summary_is_refused_by_the_shape(
    mcp_session: Connect, task_secret: str, closing_task: str
) -> None:
    """`TRK-32`: сводка — обязательный аргумент закрытия, а не пожелание.

    Требование «сводка после последнего входа в `in_progress`» никуда не делось, но
    теперь оно ещё и в форме вызова: закрыть задачу, не написав справку преемнику,
    нечем.
    """
    key = closing_task
    async with mcp_session(task_secret) as session:
        result = await session.call_tool(
            "close_task",
            {
                "key": key,
                "verdicts": [{"check_no": 1, "outcome": "passed"}],
            },
        )

    assert result.is_error, tool_text(result)


async def test_a_repeated_closing_answers_with_the_first_result(
    mcp_session: Connect, task_secret: str, closing_task: str
) -> None:
    """Повтор по ключу идемпотентности не закрывает задачу второй раз.

    Случай не надуманный: закрытие — последний вызов агента, и оборваться между
    отправкой и ответом он может ровно на нём. Повтор обязан ответить первым
    результатом, а не отказом «переход не из таблицы» с уже закрытой задачей.
    """
    key = closing_task
    arguments: dict[str, Any] = {
        "key": key,
        "summary": CLOSING_SUMMARY,
        "verdicts": [
            {"check_no": 1, "outcome": "passed", "evidence": "Прогон зелёный"},
            {"check_no": 2, "outcome": "passed", "evidence": "Линтер чист"},
        ],
        "idempotency_key": str(uuid.uuid4()),
    }

    async with mcp_session(task_secret) as session:
        first = await call(session, "close_task", **arguments)
        again = await call(session, "close_task", **arguments)
        conflict = await refuse(
            session,
            "close_task",
            **{**arguments, "summary": {**CLOSING_SUMMARY, "done": "Совсем другое"}},
        )
        summaries = await call(session, "list_task_entries", key=key, types=["summary"])

    assert first == again
    assert "idempotency_key_reused" in conflict
    assert summaries["total"] == 1


# --- Связи ----------------------------------------------------------------------------


async def test_a_link_is_named_from_the_side_that_asks(
    mcp_session: Connect, task_secret: str, open_task: Task, project: Project
) -> None:
    """`blocks` у одной стороны — `blocked_by` у другой; строка при этом одна."""
    del project
    key = open_task.key
    async with mcp_session(task_secret) as session:
        blocker = await call(
            session,
            "create_task",
            project="TRK",
            area="TRK/core",
            title="Блокер",
            description="Пока не закрыт",
        )
        await call(session, "link", key=key, kind="blocked_by", other=blocker["key"])
        blocked = await call(session, "list_task_links", key=key)
        other_side = await call(session, "list_task_links", key=blocker["key"])
        counted = await call(session, "get_task", key=key)
        refused = await refuse(session, "transition", key=key, to="in_progress")

        await call(session, "unlink", key=blocker["key"], kind="blocks", other=key)
        unlinked = await call(session, "get_task", key=key)
        unlinked_links = await call(session, "list_task_links", key=key)

    assert [item["this_task_is"] for item in blocked["items"]] == ["blocked_by"]
    assert [item["this_task_is"] for item in other_side["items"]] == ["blocks"]
    assert counted["relations"]["blocked_by"] == 1
    assert counted["features"]["blocked"] is True
    assert "task_blocked" in refused
    assert unlinked_links["items"] == []
    assert unlinked["relations"]["blocked_by"] == 0
    assert unlinked["features"]["blocked"] is False


async def test_link_and_unlink_answer_with_the_filed_entry_numbers(
    mcp_session: Connect, task_secret: str, task: Task, project: Project
) -> None:
    """TRK-144: ответ `link`/`unlink` называет номера обеих подшитых записей, без эха
    входа (`kind`, `other`) и без выдуманного `removed`, которое иначе не бывает.
    """
    del project
    key = task.key
    async with mcp_session(task_secret) as session:
        other = await call(
            session, "create_task", project="TRK", area="TRK/core", title="Другая", description="д"
        )
        other_key = other["key"]

        linked = await call(session, "link", key=key, kind="blocks", other=other_key)
        own_after_link = await call(session, "get_task", key=key)
        other_after_link = await call(session, "get_task", key=other_key)

        unlinked = await call(session, "unlink", key=key, kind="blocks", other=other_key)
        own_after_unlink = await call(session, "get_task", key=key)
        other_after_unlink = await call(session, "get_task", key=other_key)

    assert set(linked) == {"key", "entry", "other_entry"}
    assert linked["key"] == key
    own_added = own_after_link["last_entries"][-1]
    other_added = other_after_link["last_entries"][-1]
    assert (own_added["no"], own_added["type"]) == (linked["entry"], "link_added")
    assert (other_added["no"], other_added["type"]) == (linked["other_entry"], "link_added")
    assert other_added["target"]["key"] == key

    assert set(unlinked) == {"key", "entry", "other_entry"}
    assert unlinked["key"] == key
    own_removed = own_after_unlink["last_entries"][-1]
    other_removed = other_after_unlink["last_entries"][-1]
    assert (own_removed["no"], own_removed["type"]) == (unlinked["entry"], "link_removed")
    assert (other_removed["no"], other_removed["type"]) == (unlinked["other_entry"], "link_removed")


async def test_a_link_to_itself_is_refused(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    """Связь задачи с самой собой не бывает ничем осмысленным."""
    async with mcp_session(task_secret) as session:
        failure = await refuse(session, "link", key=task.key, kind="relates", other=task.key)

    assert "link_self_not_allowed" in failure


async def test_a_closed_task_carries_its_continuation_but_takes_no_blocker(
    mcp_session: Connect, task_secret: str, task: Task, project: Project
) -> None:
    """Главная проверка TRK-10 в MCP: продолжение видно из `get_task` закрытой задачи.

    Ключ и статус продолжения лежат в связях пакета — `read_entries` для родословной не
    нужен. `blocked_by` при этом по-прежнему отклоняется: закрытую задачу не делают
    заблокированной задним числом.
    """
    del project
    key = task.key
    async with mcp_session(task_secret) as session:
        await call(session, "transition", key=key, to="cancelled", reason="вышло не то")
        continuation = await call(
            session,
            "create_task",
            project="TRK",
            area="TRK/core",
            title="Продолжение",
            description="Выросло из отменённой",
        )
        await call(session, "link", key=continuation["key"], kind="relates", other=key)
        closed_package = await call(session, "get_task", key=key)
        closed_links = await call(session, "list_task_links", key=key)
        grown_links = await call(session, "list_task_links", key=continuation["key"])
        refused = await refuse(
            session, "link", key=continuation["key"], kind="blocked_by", other=key
        )

    assert closed_package["task"]["status"] == "cancelled"
    assert [
        (item["this_task_is"], item["key"], item["status"]) for item in closed_links["items"]
    ] == [("relates", continuation["key"], "backlog")]
    assert [(item["this_task_is"], item["key"]) for item in grown_links["items"]] == [
        ("relates", key)
    ]
    assert "task_closed" in refused


# --- Реестры --------------------------------------------------------------------------


async def test_get_project_carries_the_context_shared_by_its_tasks(
    mcp_session: Connect, task_secret: str, bare_project: Project
) -> None:
    """В карточке задачи только ключ и название: описание запрашивают отдельно."""
    async with mcp_session(task_secret) as session:
        read = await call(session, "get_project", key="trk")

    # Атрибутов у нового проекта нет (TRK-157), решений (TRK-554), заметок (TRK-657) и
    # областей (TRK-555) тоже; списков в ответе нет вовсе, а числа — нули. Дело проекта
    # открывается записью `created` (TRK-156): она одна.
    assert read == {
        "key": bare_project.key,
        "title": bare_project.title,
        "description": bare_project.description,
        "archived_at": None,
        "attribute_count": 0,
        "decision_count": 0,
        "finding_count": 0,
        "area_count": 0,
        "see_also_count": 0,
        "entry_count": 1,
    }


async def test_list_projects_is_the_entry_point_when_no_key_is_known(
    mcp_session: Connect,
    task_secret: str,
    db_session: AsyncSession,
    main_actor: Actor,
    project: Project,
) -> None:
    """Агент без контекста репозитория находит проекты сам, а описание берёт у выбранного.

    Строка списка — ровно ключ и название: описание проекта бывает длинным, и в выдаче,
    где проектов много, оно стоило бы контекста больше, чем сам выбор.
    """
    del project
    await projects_service.create_project(
        db_session, actor=main_actor, key="UI", title="Интерфейс", description="Фронтенд"
    )

    async with mcp_session(task_secret) as session:
        listed = await call(session, "list_projects")
        first = await call(session, "list_projects", limit=1)
        second = await call(session, "list_projects", limit=1, cursor=first["next_cursor"])
        chosen = await call(session, "get_project", key=first["items"][0]["key"])

    # Порядок страниц здесь не проверяется: проекты одного теста заведены в одной
    # транзакции, `created_at` у них общий, и пара `(created_at, id)` вырождается в
    # сортировку по случайным UUID (`TRK/testing#15`). Проверяется полнота
    # выдачи и то, что страницы не пересекаются.
    assert listed["next_cursor"] is None
    assert sorted(item["key"] for item in listed["items"]) == ["TRK", "UI"]
    assert all("description" not in item for item in listed["items"]), "описание в списке"
    assert len(first["items"]) == 1
    assert first["next_cursor"] is not None
    assert second["items"] != first["items"], "курсор повторил страницу"
    assert sorted(item["key"] for item in first["items"] + second["items"]) == ["TRK", "UI"]
    assert chosen["key"] == first["items"][0]["key"]
    assert chosen["description"], "описание отдаёт только get_project"


async def test_the_main_scope_runs_the_registries(
    mcp_session: Connect, main_secret: str, project: Project
) -> None:
    """Проекты и участники заводятся из MCP; токены — нет, и не будут.

    TRK-144: ответы `create_project`/`update_project`/`register_participant`/
    `update_participant` называют только ключ или имя — без эха названия, описания и
    рода, которые вызывающий и так прислал сам. Итог проверяется чтением: `get_project`
    и `list_participants` — источник правды, а не короткий ответ правки.
    """
    del project
    async with mcp_session(main_secret) as session:
        created = await call(
            session, "create_project", key="ops", title="Эксплуатация", description="Дежурства"
        )
        renamed = await call(session, "update_project", key="OPS", title="Эксплуатация и дежурства")
        registered = await call(
            session,
            "register_participant",
            kind="agent",
            name="Release_Bot",
            description="Релизный бот",
        )
        described = await call(
            session, "update_participant", name="release_bot", description="Ведёт выкладки"
        )
        stored_project = await call(session, "get_project", key="OPS")
        index = (await call(session, "list_project_entries", key="OPS"))["items"]
        participants = await call(session, "list_participants")

    # Ответ короткий: ключ или имя, канонизированные по регистру, и ничего сверх.
    assert created == {"key": "OPS"}
    assert renamed == {"key": "OPS"}
    assert registered == {"name": "release_bot"}
    assert described == {"name": "release_bot"}

    # Итог правки — у того, кто его хранит: переименование не стёрло описание
    # («Дежурства» пережили `update_project` без своего поля), а `update_participant`
    # переписало только описание, не тронув род.
    assert stored_project == {
        "key": "OPS",
        "title": "Эксплуатация и дежурства",
        "description": "Дежурства",
        "archived_at": None,
        "attribute_count": 0,
        "decision_count": 0,
        "finding_count": 0,
        "area_count": 0,
        "see_also_count": 0,
        "entry_count": 2,
    }
    # Правка названия осталась в деле проекта (TRK-156), а не пропала без следа.
    assert [line["type"] for line in index] == ["created", "field_changed"]
    bot = next(item for item in participants["items"] if item["name"] == "release_bot")
    assert bot == {"kind": "agent", "name": "release_bot", "description": "Ведёт выкладки"}


async def test_a_shared_token_signs_its_entries_with_the_label(
    mcp_session: Connect, shared_secret: str, task: Task
) -> None:
    """Тот же заголовок, что и в REST: вторая схема представления проектом запрещена."""
    async with mcp_session(shared_secret, label="nightly_agent") as session:
        entry = await call(
            session,
            "add_entry",
            key=task.key,
            type="note",
            title="Ночной прогон прошёл",
        )

    assert entry["author"] == {"kind": "agent", "signature": "nightly_agent"}


# --- Описание поиска: примеры оттуда обязаны работать ---------------------------------


def _query_description() -> str:
    """Описание поля `query`, как его увидит модель, — из самого объявления аргумента."""
    return str(QueryArg.__metadata__[0].description)


def test_every_query_example_of_the_tool_description_parses() -> None:
    """Обзорная проверка 3: примеры описания — рабочие запросы, а не иллюстрации.

    Примеры и описание не две копии, а одна: описание собрано из `QUERY_EXAMPLES`.
    Поэтому тест берёт список у домена и требует двух вещей сразу — что каждый пример
    разбирается и что он дошёл до текста, который прочтёт модель. Разойтись им негде.

    Разбирать текст описания обратно — регуляркой по строкам списка — было бы хуже, чем
    бесполезно: проверка зависела бы от вёрстки абзаца, а не от того, что в нём сказано,
    и молча перестала бы что-либо проверять от смены дефиса на звёздочку.
    """
    described = _query_description()

    assert len(QUERY_EXAMPLES) >= 3, "описание обязано показывать язык примерами, не одними словами"
    for example in QUERY_EXAMPLES:
        assert parse_query(example).root is not None, example
        assert f"`{example}`" in described, f"пример {example} не дошёл до описания"

    # Хотя бы один показывает оператор в его настоящем месте — после двоеточия. Ищется
    # он по разбору, а не по виду строки: у разобранного условия оператор — поле.
    assert any(
        condition.operator is not Operator.EQ
        for example in QUERY_EXAMPLES
        for condition in _conditions_of(parse_query(example))
    )


def _conditions_of(parsed: SearchFilter) -> list[Condition]:
    """Все условия разобранного запроса, вглубь по группам."""

    def walk(node: Node | None) -> list[Condition]:
        if node is None:
            return []
        if isinstance(node, Condition):
            return [node]
        return [item for child in node.nodes for item in walk(child)]

    return walk(parsed.root)


async def test_every_search_field_is_reachable_from_the_tool_itself(
    mcp_session: Connect, task_secret: str
) -> None:
    """Поле отбора названо там, где агент его ищет: в описании языка и в аргументах.

    Поле, о котором сказано только в исходниках, для агента не существует: он выбирает
    из того, что перечислено в описании инструмента. Проверка идёт по `searchable_names`,
    поэтому следующее поле само потребует себе места, а не будет забыто молча.

    Аргументов при этом меньше, чем полей: вычисляемые признаки со сравнением
    (`open_questions: > 0`) структурным параметром не выражаются — у них точное число.
    Здесь проверяется то, что выражается: поля-значения обязаны быть и там, и там.
    """
    described = _query_description()
    async with mcp_session(task_secret) as session:
        listed = {tool.name: tool for tool in (await session.list_tools()).tools}
    arguments = set(listed["search_tasks"].input_schema["properties"])

    for name in searchable_names():
        assert f"`{name}`" in described, f"поле {name} не названо в описании языка"

    for name in ("key", "project", "parent", "under", "status", "assignee", "priority", "text"):
        assert name in arguments, f"поле {name} не выражается структурным параметром"


def test_the_description_names_the_wrong_shape_and_it_is_really_wrong() -> None:
    """Ошибочная форма названа в описании прямо — и остаётся ошибочной в разборе.

    Названа она потому, что её приносят из SQL раз за разом. А проверяется потому, что
    описание, объявившее ошибкой то, что на самом деле работает, — хуже молчания.
    """
    description = _query_description()

    assert QUERY_WRONG_SHAPE in description
    with pytest.raises(InvalidSearchQueryError):
        parse_query(QUERY_WRONG_SHAPE)


async def test_get_task_counts_the_links_and_list_task_links_names_them(
    mcp_session: Connect,
    db_session: AsyncSession,
    task_actor: Actor,
    project: Project,
    task_secret: str,
) -> None:
    """TRK-859: родитель, двое детей и три `relates`
    — числом в `get_task`, строками в методе.

    В ответе `get_task` нет полей `children` и `links`; метод отдаёт ровно шесть строк с
    `key`, `this_task_is` и `title`, а вид назван ролью спрошенной задачи.
    """
    middle = await make_task(
        db_session, actor=task_actor, project=project, title="средняя", description="описание"
    )
    others = [
        await make_task(
            db_session, actor=task_actor, project=project, title=f"др {n}", description="описание"
        )
        for n in range(6)
    ]
    parent, kids, related = others[0], others[1:3], others[3:]
    await links_service.add_link(db_session, parent, middle, actor=task_actor, kind=LinkKind.PARENT)
    for kid in kids:
        await links_service.add_link(
            db_session, middle, kid, actor=task_actor, kind=LinkKind.PARENT
        )
    for item in related:
        await links_service.add_link(
            db_session, middle, item, actor=task_actor, kind=LinkKind.RELATES
        )
    middle_key, parent_key = middle.key, parent.key
    kid_keys = [kid.key for kid in kids]

    async with mcp_session(task_secret) as session:
        package = await call(session, "get_task", key=middle_key)
        listed = await call(session, "list_task_links", key=middle_key)
        from_parent = await call(session, "list_task_links", key=parent_key)
        declared = {tool.name: tool.output_schema for tool in (await session.list_tools()).tools}

    assert not {"children", "links"} & set(package)
    assert package["parent"] == {"key": parent_key, "title": "др 0", "status": "backlog"}
    assert package["relations"] == {"child_count": 2, "blocks": 0, "blocked_by": 0, "relates": 3}
    jsonschema.validate(listed, declared["list_task_links"])
    assert len(listed["items"]) == 6
    assert all({"key", "this_task_is", "title"} <= set(line) for line in listed["items"])
    assert sorted((line["this_task_is"], line["key"]) for line in listed["items"]) == sorted(
        [("child", parent_key)]
        + [("parent", key) for key in kid_keys]
        + [("relates", item.key) for item in related]
    )
    assert [(line["this_task_is"], line["key"]) for line in from_parent["items"]] == [
        ("parent", middle_key)
    ]
    assert listed["next_cursor"] is None


async def _long_linked_task(
    db_session: AsyncSession,
    task_actor: Actor,
    project: Project,
    count: int,
    filler: str = "я",
) -> tuple[str, list[str]]:
    """Задача с `count` связями; у каждой другой задачи название в 255 знаков из `filler`."""
    hub = await make_task(
        db_session, actor=task_actor, project=project, title="узел", description="описание"
    )
    kinds = (LinkKind.BLOCKS, LinkKind.BLOCKED_BY, LinkKind.RELATES, LinkKind.PARENT)
    keys: list[str] = []
    for number in range(count):
        other = await make_task(
            db_session,
            actor=task_actor,
            project=project,
            title=f"{number:03}" + filler * 252,
            description="описание",
        )
        await links_service.add_link(
            db_session, hub, other, actor=task_actor, kind=kinds[number % len(kinds)]
        )
        keys.append(other.key)
    return hub.key, keys


async def test_list_task_links_walks_every_link_once_by_pages(
    mcp_session: Connect,
    db_session: AsyncSession,
    task_actor: Actor,
    project: Project,
    task_secret: str,
) -> None:
    """TRK-859: связей больше одной страницы — обход даёт каждую ровно один раз, по порядку."""
    hub_key, keys = await _long_linked_task(db_session, task_actor, project, 12)

    async with mcp_session(task_secret) as session:
        walked: list[str] = []
        cursor = None
        pages = 0
        while True:
            answer = await call(session, "list_task_links", key=hub_key, limit=5, cursor=cursor)
            pages += 1
            assert len(answer["items"]) <= 5
            walked += [item["key"] for item in answer["items"]]
            cursor = answer["next_cursor"]
            if cursor is None:
                break
        whole = await call(session, "list_task_links", key=hub_key, limit=MAX_LINKS_PAGE)
        too_big = await refuse(session, "list_task_links", key=hub_key, limit=MAX_LINKS_PAGE + 1)
        broken = await refuse(session, "list_task_links", key=hub_key, cursor="не курсор")
        declared = {tool.name: tool.input_schema for tool in (await session.list_tools()).tools}

    assert pages == 3
    # Время связей в одной транзакции одно, порядок равных решает `id`: он один на любой странице.
    assert walked == [item["key"] for item in whole["items"]]
    assert sorted(walked) == sorted(keys)
    assert whole["next_cursor"] is None
    assert "invalid_page_size" in too_big
    assert "invalid_cursor" in broken
    assert set(declared["list_task_links"]["properties"]) == {"key", "limit", "cursor"}


async def test_a_full_page_of_task_links_stays_under_the_response_limit(
    mcp_session: Connect,
    db_session: AsyncSession,
    task_actor: Actor,
    project: Project,
    task_secret: str,
) -> None:
    """TRK-859: страница при наибольшем `limit` и названиях по 255 знаков — не длиннее 35 000.

    Длина — в знаках компактного JSON `structuredContent`, как в расчёте TRK-857#15. Ключи
    здесь короче наибольшего (36 знаков), разницу добавляет расчёт: каждая строка.
    """
    hub_key, _ = await _long_linked_task(db_session, task_actor, project, MAX_LINKS_PAGE + 3)

    async with mcp_session(task_secret) as session:
        result = await session.call_tool(
            "list_task_links", {"key": hub_key, "limit": MAX_LINKS_PAGE}
        )

    assert not result.is_error
    rows = result.structured_content["items"]
    assert len(rows) == MAX_LINKS_PAGE
    assert result.structured_content["next_cursor"] is not None
    assert all(len(row["title"]) == 255 for row in rows)
    structured = len(
        json.dumps(result.structured_content, ensure_ascii=False, separators=(",", ":"))
    )
    total = structured + (MAX_TASK_KEY_LENGTH - len(rows[0]["key"])) * len(rows)
    print(f"LINKS_PAGE rows={len(rows)} structured={structured} total={total}")
    assert total <= 35_000
