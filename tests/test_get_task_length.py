"""Граница длины ответов `get_task` и `list_task_decisions` по пределам кода (TRK-866).

Ответ собирается из форм ответа вручную, и каждое поле стоит на своём пределе: названия по
255 знаков, ключ задачи 36, подписи 64, жёсткие пределы текстов задачи H (TRK/mcp#89).
Базу тест не трогает: длина считается по пределам кода, а не по данным установки
(TRK-857#25: таблица занижает строку, итог задаёт этот тест). Предел ответа W = 35 000
(TRK/mcp#88), мерится компактный JSON `structuredContent`.

В `get_task` списков, кроме шапок последних записей дела (TRK-807, пять по 692 знака,
заложены константой), нет: вопросы, замечания, обсуждения, блокеры, решения и записи
после правки идут числом (заключение TRK~53#7).
"""

import json
from datetime import UTC, datetime

import pytest

from app.domain.tasks import MAX_DECISIONS, MAX_TASK_KEY_LENGTH
from app.mcp.tools.case.views import EntryView, RefView
from app.mcp.tools.discussions.list_discussions import (
    MAX_DISCUSSIONS_PAGE,
    ConclusionRefView,
    DiscussionRowView,
)
from app.mcp.tools.tasks.get_task import LinkOtherView, RelationsView, TaskPackageView
from app.mcp.tools.tasks.list_task_decisions import (
    DecisionSuccessorView,
    TaskDecisionsView,
    TaskDecisionView,
)
from app.mcp.tools.tasks.state import (
    StateSummaryView,
    StateTransitionView,
    StateWarningView,
    TaskStateView,
)
from app.mcp.tools.tasks.views import FeaturesView, TaskAreaView, TaskProjectView, TaskView
from app.mcp.views import AuthorView, page

W = 35_000
#: Пять шапок последних записей дела (TRK-807): 5 × 692 по TRK-857#14.
RESERVED_HEADERS = 5 * 692
#: Жёсткие пределы H текстов задачи (TRK/mcp#89, TRK-872#16): сумма 13 235.
TEXTS = {
    "title": 255,
    "description": 1_540,
    "goal": 825,
    "context": 5_280,
    "constraints": 1_430,
    "output": 1_265,
}
CHECKS_TOTAL = 2_640

MOMENT = datetime(2026, 11, 29, 21, 54, 5, 12411, tzinfo=UTC)
TITLE = "я" * 255
SHORT = "я" * 100
KEY = "K" * MAX_TASK_KEY_LENGTH
DECISION_REF = "P" * 16 + "/" + "a" * 32 + "#999999"
BIG = 999_999


def _summary() -> EntryView:
    """Сводка на пределах: названия и части по H (TRK-872#16), 50 ссылок с названием цели."""
    return EntryView(
        id="i" * 36,
        seq=BIG,
        no=BIG,
        task_key=KEY,
        project_key=None,
        type="summary",
        author=AuthorView(kind="agent", signature="s" * 64),
        title=TITLE,
        body="я" * 6_600,
        payload={
            "done": "я" * 2_200,
            "remaining": "я" * 1_100,
            "blockers": "я" * 550,
            "next_step": "я" * 660,
            "unmeasured": "я" * 1_100,
        },
        refs=[RefView(ref="я" * 300, title="я" * 100, title_length=255)] * 50,
        created_at=MOMENT,
        action_id="a" * 36,
    )


def _package(with_summary: bool = False) -> TaskPackageView:
    author = AuthorView(kind="agent", signature="s" * 64)
    card = TaskView(
        id="i" * 36,
        key=KEY,
        previous_keys=[],
        project=TaskProjectView(
            key="P" * 16, title=TITLE, description="я" * 320, archived_at=MOMENT
        ),
        area=TaskAreaView(
            address="P" * 16 + "/" + "a" * 32,
            title=TITLE,
            description="я" * 320,
            archived_at=MOMENT,
        ),
        **{name: "я" * size for name, size in TEXTS.items()},  # type: ignore[arg-type]
        checks=["я" * (CHECKS_TOTAL // 4)] * 4,
        status="in_progress",
        assignee="a" * 64,
        priority="critical",
        not_before=MOMENT,
        version=BIG,
        created_by=author,
        created_at=MOMENT,
        updated_at=MOMENT,
    )
    state = TaskStateView(
        status="in_progress",
        last_transition=StateTransitionView(
            no=BIG,
            from_status="in_progress",
            to_status="cancelled",
            at="2026-11-29T21:54Z",
            by="s" * 64,
            reason="я" * 160,
        ),
        last_summary=StateSummaryView(
            no=BIG,
            at="2026-11-29T21:54Z",
            next_step="я" * 160,
            blockers="я" * 160,
            unmeasured="я" * 200,
        ),
        after_summary=BIG,
        recent=["#999999 verdict " + "s" * 64 + " 2026-11-29T21:54Z: " + SHORT] * 4,
        recent_total=BIG,
        warning=StateWarningView(no=BIG, by="s" * 64, title=SHORT),
        blockers=BIG,
        hidden_blockers=BIG,
        children=dict.fromkeys(("backlog", "open", "in_progress", "done", "cancelled"), BIG),
        decisions_after_card=BIG,
        discussions_after_card=BIG,
        project_decisions_after_card=[],
    )
    return TaskPackageView(
        state=state,
        task=card,
        parent=LinkOtherView(key=KEY, title=TITLE, status="in_progress"),
        relations=RelationsView(child_count=BIG, blocks=BIG, blocked_by=BIG, relates=BIG),
        decision_count=MAX_DECISIONS,
        features=FeaturesView(
            blocked=True,
            deferred=True,
            open_questions=BIG,
            open_blocking_questions=BIG,
            open_remarks=BIG,
            open_warnings=BIG,
            open_drafts=BIG,
            last_summary_at=MOMENT,
            last_entry_at=MOMENT,
        ),
        discussion_count=BIG,
        summary=_summary() if with_summary else None,
        transitions=["backlog", "open", "in_progress", "done", "cancelled"],
        index=[],
    )


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _decisions() -> TaskDecisionsView:
    successor = DecisionSuccessorView(ref=DECISION_REF, title=TITLE)
    return TaskDecisionsView(
        items=[
            TaskDecisionView(
                ref=DECISION_REF, title=TITLE, status="superseded", superseded_by=successor
            )
        ]
        * MAX_DECISIONS
    )


def test_get_task_stays_under_the_limit_with_every_field_at_its_limit() -> None:
    """Без `summary`: её предел и обрезку задаёт TRK-807 (части сводки уже в `state`)."""
    card = _size(_package().model_dump(mode="json"))
    length = card + RESERVED_HEADERS
    print(f"GET_TASK_LENGTH card_and_state={card} headers={RESERVED_HEADERS} total={length}")
    assert length <= W


@pytest.mark.xfail(
    reason="ждёт TRK-807: `summary` целиком при пределах H и пятидесяти ссылках с названиями "
    "выводит ответ за 35 000 знаков",
    strict=True,
)
def test_get_task_with_the_whole_summary_stays_under_the_limit() -> None:
    card = _size(_package(with_summary=True).model_dump(mode="json"))
    length = card + RESERVED_HEADERS
    print(f"GET_TASK_WITH_SUMMARY card_and_state={card} headers={RESERVED_HEADERS} total={length}")
    assert length <= W


def test_list_task_decisions_with_twenty_full_decisions_needs_no_pages() -> None:
    """Предел 20 в домене и все поля на пределах: ответ без страниц не длиннее W."""
    data = _decisions().model_dump(mode="json")
    length = _size(data)
    print(f"LIST_TASK_DECISIONS items={len(data['items'])} total={length}")
    assert len(data["items"]) == MAX_DECISIONS
    assert length <= W


def test_a_full_page_of_list_discussions_stays_under_the_limit() -> None:
    """Страница при наибольшем `limit` и названиях по 255 знаков, с итогом в каждой строке."""
    row = DiscussionRowView(
        address="P" * 16 + "~" + "9" * 6,
        title=TITLE,
        status="closed",
        turn="human",
        open_questions=BIG,
        tasks=BIG,
        closed_at=MOMENT,
        conclusion=ConclusionRefView(no=BIG, title=TITLE),
    )
    answer = page([row] * MAX_DISCUSSIONS_PAGE, next_cursor="c" * 170)
    length = _size(answer.model_dump(mode="json"))
    extra = _size(
        page([row] * (MAX_DISCUSSIONS_PAGE + 1), next_cursor="c" * 170).model_dump(mode="json")
    )
    print(f"LIST_DISCUSSIONS_PAGE rows={MAX_DISCUSSIONS_PAGE} total={length} next={extra}")
    assert length <= W < extra
