"""Граница длины ответа `get_task` по пределам кода (TRK-866, правило 4 TRK-854).

Ответ собирается из форм ответа вручную, и каждое поле стоит на своём пределе: названия по
255 знаков (в превью — по 100 после обрезки), ключ задачи 36, адрес обсуждения и подпись
наибольшей длины, списки — по K превью. Базу тест не трогает: длина считается по пределам
кода, а не по данным установки (TRK-857#25: таблица занижает строку, итог задаёт этот тест).

В ответ входит то, что в нём останется после соседних задач: пять шапок последних записей
(TRK-807, по 692 знака) и тексты задачи на жёстких пределах H (TRK/mcp#89).
"""

import json
from dataclasses import fields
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

#: Предел ответа W = 35 000 (TRK/mcp#88, ответ владельца TRK~39#6).
W = 35_000
#: Тексты задачи в ответе — сумма жёстких пределов H (TRK/mcp#89, TRK-872#16):
#: название 255, описание 1 540, цель 825, контекст 5 280, ограничения 1 430, выход 1 265,
#: все проверки 2 640. Сумма 13 235.
T_CAP = 13_235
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
SHORT = "я" * TITLE_LIMIT
KEY = "K" * MAX_TASK_KEY_LENGTH
ADDRESS = "P" * 16 + "~" + "9" * 6


def _texts() -> dict[str, object]:
    """Название и разделы на жёстких пределах H, проверки — четыре по 660 знаков."""
    texts: dict[str, object] = {name: "я" * size for name, size in TEXTS.items()}
    texts["checks"] = ["я" * (CHECKS_TOTAL // 4)] * 4
    return texts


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


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _data(k: dict[str, int]) -> dict[str, object]:
    return _package(k).model_dump(mode="json")


def _current(data: dict[str, object]) -> dict[str, object]:
    return data


def _without_successor_titles(data: dict[str, object]) -> dict[str, object]:
    """Способ А: у `superseded_by` остаются ссылка и статус, название преемника — по ссылке."""
    for item in data["decisions"]:  # type: ignore[attr-defined]
        if item["superseded_by"] is not None:
            del item["superseded_by"]["title"]
    return data


def _decisions_count_and_preview(data: dict[str, object]) -> dict[str, object]:
    """Способ Б: `decisions` — число и первые пять с названием, остальные по ссылкам."""
    data["decision_total"] = len(data["decisions"])  # type: ignore[arg-type]
    data["decisions"] = data["decisions"][:5]  # type: ignore[index]
    return data


def _project_and_area_by_reference(data: dict[str, object]) -> dict[str, object]:
    """Способ Г к трём шапкам: описания проекта и области — в `get_project`, не в карточке."""
    card = data["task"]
    del card["project"]["description"]  # type: ignore[index]
    if card["area"] is not None:  # type: ignore[index]
        del card["area"]["description"]  # type: ignore[index]
    return data


#: Способы уложить ответ в W: преобразование ответа и число шапок TRK-807 (692 знака каждая).
VARIANTS = {
    "current": (_current, 5),
    "A_no_successor_title": (_without_successor_titles, 5),
    "B_decisions_preview_5": (_decisions_count_and_preview, 5),
    "C_three_headers": (_current, 3),
    "D_three_headers_no_descriptions": (_project_and_area_by_reference, 3),
}


def _length(k: dict[str, int], variant: str = "current") -> int:
    transform, headers = VARIANTS[variant]
    return _size(transform(_data(k))) + headers * 692


FIELDS = tuple(f.name for f in fields(PREVIEW))
NONE = dict.fromkeys(FIELDS, 0)


def _derive(variant: str) -> dict[str, int]:
    """K по кругу в порядке обсуждения, вопросы, замечания, блокеры, записи после правки."""
    chosen = dict(NONE)
    grew = True
    while grew:
        grew = False
        for name in FIELDS:
            trial = {**chosen, name: chosen[name] + 1}
            if _length(trial, variant) <= W:
                chosen, grew = trial, True
    return chosen


def _cost(key: str, value: object) -> int:
    """Знаки поля в объекте: ключ, двоеточие, значение и запятая."""
    return len(key) + 4 + _size(value)


def test_print_the_budget_table() -> None:
    data = _data(NONE)
    card = data["task"]
    rows = {f"card.{key}": _cost(key, value) for key, value in card.items()}  # type: ignore[attr-defined]
    decision = data["decisions"][0]  # type: ignore[index]
    rows |= {f"decision.{key}": _cost(key, value) for key, value in decision.items()}
    rows |= {
        f"decision.superseded_by.{key}": _cost(key, value)
        for key, value in decision["superseded_by"].items()
    }
    state = data["state"]
    rows |= {f"state.{key}": _cost(key, value) for key, value in state.items()}  # type: ignore[attr-defined]
    rest = {
        key: _cost(key, value)
        for key, value in data.items()  # type: ignore[attr-defined]
        if key not in ("task", "decisions", "state")
    }
    print("ROWS", json.dumps(rows, ensure_ascii=False))
    print("DECISION_ELEMENT", _size(decision), "DECISIONS", _size(data["decisions"]))
    print("REST", rest, "HEADERS", 5 * 692)
    for name in VARIANTS:
        base = _length(NONE, name)
        print(f"VARIANT {name} base={base} room={W - base} K={_derive(name)}")


def test_the_answer_with_the_chosen_previews_stays_under_the_limit() -> None:
    chosen = {name: getattr(PREVIEW, name) for name in FIELDS}
    assert _length(chosen, RECOMMENDED) <= W


@pytest.mark.parametrize("name", FIELDS)
def test_every_preview_is_as_long_as_the_limit_allows(name: str) -> None:
    """K выведен, а не взят на глаз: ещё один элемент любого превью выводит ответ за W."""
    chosen = {field: getattr(PREVIEW, field) for field in FIELDS}
    assert _length({**chosen, name: chosen[name] + 1}, RECOMMENDED) > W


#: Способ, при котором K выведены. Пока владелец не выбрал, как уложить `get_task` в W,
#: ответ с нынешним `decisions` предел превышает: ограничение TRK-866 не меняет `decisions`.
RECOMMENDED = "A_no_successor_title"


@pytest.mark.xfail(
    reason="ждёт выбора в TRK~N: названия преемников в `decisions` не дают уложить ответ "
    "в 35 000 знаков даже без превью",
    strict=True,
)
def test_the_answer_with_the_current_decisions_stays_under_the_limit() -> None:
    chosen = {name: getattr(PREVIEW, name) for name in FIELDS}
    assert _length(chosen, "current") <= W
