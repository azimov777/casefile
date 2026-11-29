"""`get_task`: списки числом и превью до K (TRK-866, правило 6 программы TRK-854).

Открытые вопросы, замечания, обсуждения, блокеры и записи после правки карточки идут
числом и превью с названием; полных записей в ответе нет. Здесь у задачи на один элемент
больше K у каждого вида и задача без них; длину ответа при пределах каждого поля считает
`tests/test_get_task_length.py`.
"""

from tests.conftest import Connect, call

from app.db.models.task import Task
from app.mcp.tools.tasks.state import PREVIEW

QUESTION = "Хранить ли дела отменённых задач вечно?"


async def test_a_task_without_lists_has_zeros_and_empty_previews(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    async with mcp_session(task_secret) as session:
        package = await call(session, "get_task", key=task.key)

    state = package["state"]
    assert (package["discussion_total"], package["discussions"]) == (0, [])
    assert (state["questions"], state["remarks"], state["blockers"]) == ([], [], [])
    assert (state["blocker_total"], state["blockers_hidden"]) == (0, 0)
    assert (state["decisions_after_card"], state["decisions_after_card_total"]) == ([], 0)
    assert (state["discussions_after_card"], state["discussions_after_card_total"]) == ([], 0)
    assert package["features"]["open_questions"] == package["features"]["open_remarks"] == 0
    assert "questions" not in package and "remarks" not in package


async def test_each_list_is_a_count_and_a_preview_of_k_with_titles(
    mcp_session: Connect, task_secret: str, task: Task
) -> None:
    key = task.key
    questions = PREVIEW.questions + 1
    discussions = PREVIEW.discussions + 1
    async with mcp_session(task_secret) as session:
        addresses = [
            (await call(session, "ask", key=key, addressees=["owner"], title=f"{QUESTION} {n}"))[
                "discussion"
            ]
            for n in range(discussions)
        ]
        for n in range(questions - discussions):
            await call(
                session, "ask", key=addresses[0], addressees=["owner"], title=f"Ещё вопрос {n}"
            )
        for n in range(PREVIEW.remarks + 1):
            await call(session, "add_entry", key=key, type="remark", title=f"Замечание {n}")
        for n in range(PREVIEW.decisions_after_card + 1):
            await call(session, "add_entry", key=key, type="decision", title=f"Решение {n}")
        blockers = [
            await call(
                session,
                "create_task",
                project="TRK",
                area="TRK/core",
                title=f"Блокер {n}",
                description="Not ready",
            )
            for n in range(PREVIEW.blockers + 1)
        ]
        for blocker in blockers:
            await call(session, "link", key=key, kind="blocked_by", other=blocker["key"])
        package = await call(session, "get_task", key=key)
        brief = await call(session, "get_task", key=key, brief=True)

    state = package["state"]
    features = package["features"]
    assert (features["open_questions"], features["open_remarks"]) == (
        questions,
        PREVIEW.remarks + 1,
    )
    assert len(state["questions"]) == PREVIEW.questions
    assert len(state["remarks"]) == PREVIEW.remarks
    assert package["discussion_total"] == discussions
    assert len(package["discussions"]) == PREVIEW.discussions
    assert state["blocker_total"] == PREVIEW.blockers + 1
    assert len(state["blockers"]) == PREVIEW.blockers
    assert state["decisions_after_card_total"] == PREVIEW.decisions_after_card + 1
    assert len(state["decisions_after_card"]) == PREVIEW.decisions_after_card
    assert state["discussions_after_card_total"] >= PREVIEW.discussions_after_card + 1
    assert len(state["discussions_after_card"]) == PREVIEW.discussions_after_card
    previews = (
        state["questions"],
        state["remarks"],
        state["blockers"],
        state["decisions_after_card"],
        state["discussions_after_card"],
        package["discussions"],
    )
    for preview in previews:
        assert preview and all(item["title"] for item in preview)
    # Новые первыми: последнее замечание и последнее решение стоят впереди.
    assert state["remarks"][0]["title"] == f"Замечание {PREVIEW.remarks}"
    assert state["decisions_after_card"][0]["title"] == f"Решение {PREVIEW.decisions_after_card}"
    assert package["discussions"][0]["open_questions"] >= 1
    assert brief["state"] == state
