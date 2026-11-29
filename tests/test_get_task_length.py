"""Граница длины ответа `get_task` по пределам кода (TRK-866, правило 4 TRK-854).

Ответ собирается из форм ответа вручную, и каждое поле стоит на своём пределе: названия по
255 знаков (в превью — по 100 после обрезки), ключ задачи 36, адрес обсуждения и подпись
наибольшей длины, списки — по K превью. Базу тест не трогает: длина считается по пределам
кода, а не по данным установки (TRK-857#25: таблица занижает строку, итог задаёт этот тест).

В ответ входят то, что в нём останется после соседних задач: пять шапок последних записей
(TRK-807) занимают `RESERVED_HEADERS`, тексты задачи — `T_CAP` (TRK-872 выберет предел).
"""

import json
from datetime import UTC, datetime

import pytest

from app.domain.state import TITLE_LIMIT
from app.domain.tasks import MAX_DECISIONS, MAX_TASK_KEY_LENGTH
from app.mcp.tools.tasks.get_task import (
    CitedDecisionView,
    ConclusionRefView,
    DecisionRefView,
    LinkOtherView,
    RelationsView,
    TaskDiscussionView,
    TaskPackageView,
)
from app.mcp.tools.tasks.state import (
    PREVIEW,
    StateBlockerView,
    StateDiscussionEntryView,
    StateEntryView,
    StateQuestionView,
    StateRemarkView,
    StateSummaryView,
    StateTransitionView,
    StateWarningView,
    TaskStateView,
)
from app.mcp.tools.tasks.views import (
    FeaturesView,
    TaskAreaView,
    TaskProjectView,
    TaskView,
)
from app.mcp.views import AuthorView

#: Предел ответа: TRK~39#4 ещё не решён — 35 000 или 38 000. При 35 000 постоянная часть
#: (без превью) больше предела на 1 436 знаков при наибольших значениях каждого поля, поэтому
#: K выведены для 38 000.
W_HIGH = 38_000
#: Пять шапок последних записей дела (TRK-807): 5 × 692 по TRK-857#14.
RESERVED_HEADERS = 3_460
#: Предел текстов задачи в ответе: наибольший из TRK-857#14 при W = 35 000; выберет TRK-872.
T_CAP = 13_271

MOMENT = datetime(2026, 11, 29, 21, 54, 5, 12411, tzinfo=UTC)
TITLE = "я" * 255
SHORT = "я" * TITLE_LIMIT
KEY = "K" * MAX_TASK_KEY_LENGTH
ADDRESS = "P" * 16 + "~" + "9" * 6


def _texts() -> dict[str, object]:
    """Название и пять разделов вместе с проверками — ровно `T_CAP` знаков."""
    sections = (T_CAP - 255 - 16) // 5
    rest = T_CAP - 255 - 16 - sections * 5
    return {
        "title": TITLE,
        "description": "я" * (sections + rest),
        "goal": "я" * sections,
        "context": "я" * sections,
        "constraints": "я" * sections,
        "output": "я" * sections,
        "checks": ["я" * 16],
    }


def _package(k: dict[str, int]) -> TaskPackageView:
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
        **_texts(),  # type: ignore[arg-type]
        status="in_progress",
        assignee="a" * 64,
        priority="critical",
        not_before=MOMENT,
        version=999_999,
        created_by=author,
        created_at=MOMENT,
        updated_at=MOMENT,
    )
    decision = DecisionRefView(
        ref="P" * 16 + "/" + "a" * 32 + "#999999", title=TITLE, status="in_force"
    )
    state = TaskStateView(
        status="in_progress",
        last_transition=StateTransitionView(
            no=999_999,
            from_status="in_progress",
            to_status="cancelled",
            at="2026-11-29T21:54Z",
            by="s" * 64,
            reason="я" * 160,
        ),
        last_summary=StateSummaryView(
            no=999_999,
            at="2026-11-29T21:54Z",
            next_step="я" * 160,
            blockers="я" * 160,
            unmeasured="я" * 200,
        ),
        after_summary=999_999,
        recent=["#999999 verdict " + "s" * 64 + " 2026-11-29T21:54Z: " + SHORT] * 4,
        recent_total=999_999,
        questions=[StateQuestionView(no=999_999, blocking=True, title=SHORT, discussion=ADDRESS)]
        * k["questions"],
        remarks=[StateRemarkView(no=999_999, title=SHORT)] * k["remarks"],
        warning=StateWarningView(no=999_999, by="s" * 64, title=SHORT),
        blockers=[StateBlockerView(key=KEY, title=SHORT)] * k["blockers"],
        blocker_total=999_999,
        blockers_hidden=999_999,
        children={
            "backlog": 999_999,
            "open": 999_999,
            "in_progress": 999_999,
            "done": 999_999,
            "cancelled": 999_999,
        },
        decisions_after_card=[StateEntryView(no=999_999, title=SHORT)] * k["decisions_after_card"],
        decisions_after_card_total=999_999,
        discussions_after_card=[StateDiscussionEntryView(ref=ADDRESS + "#999999", title=SHORT)]
        * k["discussions_after_card"],
        discussions_after_card_total=999_999,
        project_decisions_after_card=[],
    )
    return TaskPackageView(
        state=state,
        task=card,
        parent=LinkOtherView(key=KEY, title=TITLE, status="in_progress"),
        relations=RelationsView(
            child_count=999_999, blocks=999_999, blocked_by=999_999, relates=999_999
        ),
        decisions=[CitedDecisionView(**decision.model_dump(), superseded_by=decision)]
        * MAX_DECISIONS,
        features=FeaturesView(
            blocked=True,
            deferred=True,
            open_questions=999_999,
            open_blocking_questions=999_999,
            open_remarks=999_999,
            open_warnings=999_999,
            open_drafts=999_999,
            last_summary_at=MOMENT,
            last_entry_at=MOMENT,
        ),
        discussion_total=999_999,
        discussions=[
            TaskDiscussionView(
                address=ADDRESS,
                title=SHORT,
                status="closed",
                turn="human",
                open_questions=999_999,
                conclusion=ConclusionRefView(no=999_999, title=SHORT),
            )
        ]
        * k["discussions"],
        transitions=["backlog", "open", "in_progress", "done", "cancelled"],
        index=[],
    )


def _length(k: dict[str, int]) -> int:
    data = _package(k).model_dump(mode="json")
    return len(json.dumps(data, ensure_ascii=False, separators=(",", ":"))) + RESERVED_HEADERS


FIELDS = tuple(PREVIEW.__dataclass_fields__)
NONE = dict.fromkeys(FIELDS, 0)


def test_the_answer_stays_under_the_limit_with_every_field_at_its_limit() -> None:
    chosen = {name: getattr(PREVIEW, name) for name in FIELDS}
    length = _length(chosen)
    print(f"GET_TASK_LENGTH K={chosen} length={length} base={_length(NONE)}")
    assert length <= W_HIGH


@pytest.mark.parametrize("name", FIELDS)
def test_every_preview_is_as_long_as_the_limit_allows(name: str) -> None:
    """K выведен, а не взят на глаз: ещё один элемент любого превью выводит ответ за W."""
    chosen = {field: getattr(PREVIEW, field) for field in FIELDS}
    assert _length({**chosen, name: chosen[name] + 1}) > W_HIGH
