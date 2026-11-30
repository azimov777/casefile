"""`get_task` называет списки числом, а читают их методы (TRK-866, заключение TRK~53#7).

Открытые вопросы, замечания, обсуждения, блокеры, решения задачи и записи после правки идут
числом; в ответе нет ни среза, ни полной записи. Здесь у задачи по два элемента каждого
вида и задача без них; длину ответа при пределах каждого поля считает
`tests/test_get_task_length.py`.
"""

from tests.conftest import Connect, call

from app.db.models.task import Task

QUESTION = "Хранить ли дела отменённых задач вечно?"
LISTS = ("questions", "remarks", "discussions", "decisions", "children", "links")


async def test_a_task_without_lists_has_zero_counts(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    async with mcp_session(task_secret) as session:
        package = await call(session, "get_task", key=task.key)
        decisions = await call(session, "list_task_decisions", key=task.key)

    state = package["state"]
    assert (package["discussion_count"], package["decision_count"]) == (0, 0)
    assert (state["blockers"], state["hidden_blockers"]) == (0, 0)
    assert (state["decisions_after_card"], state["discussions_after_card"]) == (0, 0)
    assert package["features"]["open_questions"] == package["features"]["open_remarks"] == 0
    assert decisions == {"items": []}


async def test_every_list_is_a_number_and_a_method_lists_it(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    key = task.key
    async with mcp_session(task_secret) as session:
        first = (await call(session, "ask", key=key, addressees=["owner"], title=QUESTION))[
            "discussion"
        ]
        await call(session, "ask", key=key, addressees=["owner"], title=f"{QUESTION} ещё")
        await call(session, "ask", key=first, addressees=["owner"], title="Ещё вопрос")
        for number in range(2):
            await call(session, "add_entry", key=key, type="remark", title=f"Замечание {number}")
            await call(session, "add_entry", key=key, type="decision", title=f"Решение {number}")
        blockers = [
            await call(
                session,
                "create_task",
                project="TRK",
                area="TRK/core",
                title=f"Блокер {number}",
                description="Not ready",
            )
            for number in range(2)
        ]
        for blocker in blockers:
            await call(session, "link", key=key, kind="blocked_by", other=blocker["key"])
        package = await call(session, "get_task", key=key)
        brief = await call(session, "get_task_brief", key=key)
        discussions = await call(session, "list_discussions", task=key)
        open_rows = await call(session, "list_task_entries", key=key, open=True)
        links = await call(session, "list_task_links", key=key)

    state = package["state"]
    assert not set(LISTS) & set(package)
    assert not (set(LISTS) - {"children"}) & set(state)
    assert package["features"]["open_questions"] == 3
    assert package["features"]["open_remarks"] == 2
    assert package["discussion_count"] == len(discussions["items"]) == 2
    assert state["blockers"] == 2 and state["hidden_blockers"] == 0
    assert state["decisions_after_card"] == 2
    assert state["discussions_after_card"] >= 3
    assert [row["title"] for row in open_rows["items"]] == ["Замечание 0", "Замечание 1"]
    assert len([row for row in links["items"] if row["this_task_is"] == "blocked_by"]) == 2
    # Краткий ответ несёт те же поля, а `recent` и `after_summary` — сверх них (TRK-807).
    assert {name: brief["state"][name] for name in state} == state
