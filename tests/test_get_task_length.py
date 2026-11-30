"""Граница длины ответов `get_task` и `list_task_decisions` по пределам кода (TRK-866).

Ответ собирается из форм ответа вручную, и каждое поле стоит на своём пределе: названия по
255 знаков, ключ задачи 36, подписи 64, жёсткие пределы текстов задачи H (TRK/mcp#89).
Базу тест не трогает: длина считается по пределам кода, а не по данным установки
(TRK-857#25: таблица занижает строку, итог задаёт этот тест). Предел ответа W = 35 000
(TRK/mcp#88), мерится компактный JSON `structuredContent`.

В `get_task` списков, кроме шапок пяти последних записей дела (TRK-807, строки
`EntryRowView` на пределах), нет: вопросы, замечания, обсуждения, блокеры, решения и записи
после правки идут числом (заключение TRK~53#7). Сводка одна, целиком, в `state.last_summary`:
её части стоят на пределах H и обрезка названа в `cut`.
"""

import json
from datetime import UTC, datetime

from app.domain.tasks import MAX_DECISIONS, MAX_TASK_KEY_LENGTH
from app.mcp.tools.case.views import EntryRowView, EntryTargetView
from app.mcp.tools.discussions.list_discussions import (
    MAX_DISCUSSIONS_PAGE,
    ConclusionRefView,
    DiscussionRowView,
)
from app.mcp.tools.tasks.get_task import LAST_ENTRIES, LinkOtherView, RelationsView, TaskPackageView
from app.mcp.tools.tasks.list_task_decisions import (
    DecisionSuccessorView,
    TaskDecisionsView,
    TaskDecisionView,
)
from app.mcp.tools.tasks.state import (
    PackageStateView,
    StateFullSummaryView,
    StateTransitionView,
    StateWarningView,
)
from app.mcp.tools.tasks.views import FeaturesView, TaskAreaView, TaskProjectView, TaskView
from app.mcp.views import AuthorView, page

W = 35_000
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


def _summary() -> StateFullSummaryView:
    """Сводка на пределах H (TRK-872#16): все пять частей, обрезка названа у каждой."""
    return StateFullSummaryView(
        no=BIG,
        at="2026-11-29T21:54Z",
        done="я" * 2_200,
        remaining="я" * 1_100,
        blockers="я" * 550,
        next_step="я" * 660,
        unmeasured="я" * 1_100,
        cut=dict.fromkeys(("done", "remaining", "blockers", "next_step", "unmeasured"), BIG),
    )


def _row() -> EntryRowView:
    """Шапка записи на пределах: подпись 64, заголовок 255, цель с ключом 36 и названием 255."""
    return EntryRowView(
        no=BIG,
        type="verdict",
        author=AuthorView(kind="agent", signature="s" * 64),
        created_at=MOMENT,
        title=TITLE,
        target=EntryTargetView(kind="task", no=BIG, key=KEY, title=TITLE),
    )


def _package() -> TaskPackageView:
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
    state = PackageStateView(
        status="in_progress",
        last_transition=StateTransitionView(
            no=BIG,
            from_status="in_progress",
            to_status="cancelled",
            at="2026-11-29T21:54Z",
            by="s" * 64,
            reason="я" * 160,
        ),
        last_summary=_summary(),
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
        transitions=["backlog", "open", "in_progress", "done", "cancelled"],
        last_entries=[_row()] * LAST_ENTRIES,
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
    """Все поля на пределах, сводка целиком по H, пять шапок с названными целями."""
    length = _size(_package().model_dump(mode="json"))
    print(f"GET_TASK_LENGTH total={length}")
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
