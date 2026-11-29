"""Домен дела без базы: форма записи по типам, ссылки, выведенные заголовки.

Проверки, которым нужна база (существует ли адресат, есть ли такая запись), живут в
`tests/test_case_service.py`: домен в базу не ходит, и его правила должны быть
проверяемы без неё — иначе они незаметно переезжают в сценарий.
"""

from typing import Any

import pytest

from app.domain.case import (
    MAX_ENTRY_TITLE_LENGTH,
    MAX_SUMMARY_PART_LENGTH,
    EntryContext,
    EntryRef,
    EntryType,
    TaskRef,
    build_entry,
    parse_ref,
    read_payload,
    summary_title,
)
from app.domain.errors import EntryFieldsInvalidError, QuestionNotATaskEntryError
from app.domain.fields import FieldProblem

CONTEXT = EntryContext(task_key="TRK-1", checks=("первая", "вторая", "третья"))

#: Тот же повод, но закрывающий: у сводки в нём пятая часть, `unmeasured`.
CLOSING_CONTEXT = EntryContext(
    task_key="TRK-1", checks=("первая", "вторая", "третья"), closing=True
)

#: Первая строка `done` — то, чем сводка подписывается в описи дела.
FIRST_LINE = "Разобрался, где сгорает номер"

#: Следующий шаг заведомо не равен заголовку: на этом и держится проверка источника.
NEXT_STEP = "Перенести вызов в конец create_task"

SUMMARY = {
    "done": FIRST_LINE,
    "remaining": "Перенести выдачу номера",
    "blockers": "нет",
    "next_step": NEXT_STEP,
}

#: Закрывающая сводка: те же четыре части и пятая — риск, который проверки не мерили.
CLOSING_SUMMARY = {
    **SUMMARY,
    "unmeasured": "Живая проверка на проде не гонялась, риск считаю теоретическим",
}


def problems(error: pytest.ExceptionInfo[Any]) -> dict[str, str]:
    """Замечания в виде «поле — причина»: тесты смотрят на состав, а не на порядок."""
    return {problem["field"]: problem["reason"] for problem in error.value.details["fields"]}


# --- Тип записи ---------------------------------------------------------------------


def test_a_service_type_cannot_be_filed_by_hand() -> None:
    """Служебную запись подшивает сценарий: принять её тип снаружи — подделать историю."""
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(CONTEXT, type=EntryType.STATUS_CHANGED, title="Сам перевёл")

    assert error.value.code == "entry_fields_invalid"
    assert problems(error) == {"type": "service_type"}
    assert "status_changed" not in error.value.details["fields"][0]["allowed"]


def test_an_unknown_type_lists_the_allowed_ones() -> None:
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(CONTEXT, type="postscript", title="Что-то")

    assert problems(error) == {"type": "not_allowed"}
    assert "summary" in error.value.details["fields"][0]["allowed"]


# --- Сводка -------------------------------------------------------------------------


def test_a_summary_needs_all_four_parts_and_names_every_missing_one() -> None:
    """Обзорная проверка 1 на уровне домена: пустые части названы все сразу."""
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(
            CONTEXT, type=EntryType.SUMMARY, payload={**SUMMARY, "next_step": "", "done": ""}
        )

    assert problems(error) == {"done": "required", "next_step": "required"}


def test_a_summary_takes_its_title_from_the_first_line_of_what_was_done() -> None:
    """TRK-34: опись — хронология, поэтому источник заголовка `done`, а не `next_step`.

    Обе части здесь непустые и разные: тест краснеет и от возврата источника к
    следующему шагу, и от подмены первой строки всем текстом.
    """
    draft = build_entry(
        CONTEXT,
        type=EntryType.SUMMARY,
        payload={**SUMMARY, "done": f"\n{FIRST_LINE}\nи дописал тест"},
    )

    assert draft.title == FIRST_LINE
    assert draft.title != NEXT_STEP
    assert draft.payload["done"] == f"{FIRST_LINE}\nи дописал тест"


def test_the_next_step_no_longer_reaches_the_index() -> None:
    """Прямая проверка снятого поведения: следующий шаг в заголовок больше не попадает.

    Отдельным тестом, а не строкой в предыдущем: если источник вернут к `next_step`,
    падение должно называть именно это, а не «первая строка разобрана не так».
    """
    draft = build_entry(
        CONTEXT,
        type=EntryType.SUMMARY,
        payload={**SUMMARY, "next_step": "Закрыть задачу"},
    )

    assert draft.title == FIRST_LINE
    assert "Закрыть задачу" not in draft.title


def test_a_long_first_line_is_shortened_rather_than_refused() -> None:
    """Отклонять справку из-за длинной первой строки значило бы терять её содержимое."""
    draft = build_entry(CONTEXT, type=EntryType.SUMMARY, payload={**SUMMARY, "done": "ш" * 500})

    assert len(draft.title) == MAX_ENTRY_TITLE_LENGTH
    assert draft.title.endswith("…")


def test_a_long_first_line_is_cut_on_a_word_boundary() -> None:
    """TRK-34: посимвольная обрезка рвала слово и разметку — «…(кирпичи `shared/…»."""
    words = ("перевёл " * 40).strip()
    draft = build_entry(CONTEXT, type=EntryType.SUMMARY, payload={**SUMMARY, "done": words})

    assert draft.title.endswith("перевёл…")
    assert len(draft.title) <= MAX_ENTRY_TITLE_LENGTH


def test_a_word_boundary_cut_does_not_leave_a_dangling_separator() -> None:
    """Многоточие после запятой читается как обрыв фразы, а не как продолжение."""
    words = ("слово, " * 60).strip()
    draft = build_entry(CONTEXT, type=EntryType.SUMMARY, payload={**SUMMARY, "done": words})

    assert draft.title.endswith("слово…")


def test_a_summary_does_not_accept_a_title() -> None:
    """Второй способ задать опись развёл бы её с содержанием записи."""
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(CONTEXT, type=EntryType.SUMMARY, title="Своя строка", payload=SUMMARY)

    assert problems(error) == {"title": "not_allowed"}
    assert error.value.details["fields"][0]["derived_from"] == "done"


# --- Закрывающая сводка: пятая часть (TRK-78) ----------------------------------------


def test_a_closing_summary_without_the_unmeasured_key_is_refused() -> None:
    """Закрывающий повод требует `unmeasured` наравне с остальными четырьмя частями.

    Ключа в присланной нагрузке нет вовсе, и отказ тот же, что у части, присланной
    пустой: `required`. Непереданное и пустое — одна ошибка автора, части нет; два
    разных кода звали бы его разбираться с типом, которого он не присылал.
    """
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(CLOSING_CONTEXT, type=EntryType.SUMMARY, payload=SUMMARY)

    assert error.value.details["fields"] == [{"field": "unmeasured", "reason": "required"}]


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_closing_summary_with_a_blank_unmeasured_is_required(blank: str) -> None:
    """Пустая строка и строка из одних пробелов — тот же отказ, что и у прочих частей."""
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(
            CLOSING_CONTEXT, type=EntryType.SUMMARY, payload={**SUMMARY, "unmeasured": blank}
        )

    assert problems(error) == {"unmeasured": "required"}


def test_a_plain_summary_refuses_unmeasured_as_an_extra_field() -> None:
    """Посреди работы `unmeasured` — чужое поле: агент узнаёт, что сводка ушла без него."""
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(
            CONTEXT, type=EntryType.SUMMARY, payload={**SUMMARY, "unmeasured": "Что-нибудь"}
        )

    assert problems(error) == {"unmeasured": "not_allowed"}


def test_a_closing_summary_with_unmeasured_is_built_and_still_titled_by_done() -> None:
    """Пятая часть едет в `payload`, а заголовок остаётся первой строкой `done`."""
    draft = build_entry(CLOSING_CONTEXT, type=EntryType.SUMMARY, payload=CLOSING_SUMMARY)

    assert draft.payload["unmeasured"] == CLOSING_SUMMARY["unmeasured"]
    assert draft.title == FIRST_LINE


def test_a_too_long_unmeasured_part_is_refused() -> None:
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(
            CLOSING_CONTEXT,
            type=EntryType.SUMMARY,
            payload={**CLOSING_SUMMARY, "unmeasured": "ш" * (MAX_SUMMARY_PART_LENGTH + 1)},
        )

    assert problems(error) == {"unmeasured": "too_long"}


# --- Вопрос, ответ, вердикт ---------------------------------------------------------


#: Владелец записи — обсуждение: вопрос бывает только в его деле (TRK#51, п. 6).
DISCUSSION_CONTEXT = EntryContext(task_key="TRK~1", checks=(), discussion=True)


@pytest.mark.parametrize("type", [EntryType.QUESTION, "question"])
def test_a_question_in_a_task_case_is_refused_with_its_own_code(type: Any) -> None:
    """TRK-671: вопрос в деле задачи — `question_not_a_task_entry` с ключом задачи, раньше
    любых замечаний к форме: это не то место, а не ошибка поля."""
    with pytest.raises(QuestionNotATaskEntryError) as error:
        build_entry(CONTEXT, type=type, title="", payload={"addressees": []})

    assert error.value.code == "question_not_a_task_entry"
    assert error.value.details == {"key": "TRK-1"}


def test_a_question_needs_at_least_one_addressee_and_takes_no_blocking() -> None:
    """Признак `blocking` у вопроса обсуждения не выбирают: присланный отвергается."""
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(
            DISCUSSION_CONTEXT,
            type=EntryType.QUESTION,
            title="Что делать?",
            payload={"addressees": [], "blocking": False},
        )

    assert problems(error) == {"addressees": "required", "blocking": "not_allowed"}


def test_addressees_are_canonicalised_and_deduplicated() -> None:
    draft = build_entry(
        DISCUSSION_CONTEXT,
        type=EntryType.QUESTION,
        title="Что делать?",
        payload={"addressees": ["Owner", "owner", " OWNER "]},
    )

    assert draft.payload == {"addressees": ["owner"], "blocking": True, "options": None}


def test_a_verdict_names_the_allowed_range_of_check_numbers() -> None:
    """Обзорная проверка 6 на уровне домена: агент не обязан помнить длину списка."""
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(CONTEXT, type=EntryType.VERDICT, payload={"check_no": 5, "outcome": "passed"})

    problem = error.value.details["fields"][0]
    assert problem == {"field": "check_no", "reason": "out_of_range", "min": 1, "max": 3, "got": 5}


def test_a_verdict_takes_its_title_from_the_payload() -> None:
    draft = build_entry(
        CONTEXT,
        type=EntryType.VERDICT,
        body="Прогон зелёный",
        payload={"check_no": 2, "outcome": "failed"},
    )

    assert draft.title == "Verdict on check 2: failed"
    assert draft.payload == {"check_no": 2, "outcome": "failed"}


def test_an_answer_titles_itself_with_the_reference_to_the_question() -> None:
    draft = build_entry(CONTEXT, type=EntryType.ANSWER, body="Да", payload={"question_no": 7})

    assert draft.title == "Answer to TRK-1#7"


def test_an_answer_with_a_choice_names_it_in_the_title() -> None:
    """TRK-871: выбор лежит только в нагрузке, заголовок называет метку; без выбора — прежний."""
    chosen = build_entry(
        CONTEXT, type=EntryType.ANSWER, body="", payload={"question_no": 7, "choice": "A"}
    )
    plain = build_entry(CONTEXT, type=EntryType.ANSWER, body="Да", payload={"question_no": 7})

    assert chosen.title == "Answer to TRK-1#7: A"
    assert plain.title == "Answer to TRK-1#7"


# --- Исход ответа: снятие и замена вопроса (TRK-552) ----------------------------------


def test_an_answer_without_an_outcome_is_answered_and_carries_both_keys() -> None:
    """(а) Прежний вызов не меняется: исход по умолчанию — ответ по существу.

    Ключи исхода и замены лежат в нагрузке всегда, пустыми тоже: форма записи одна в
    любом интерфейсе, как `task` у резолюции.
    """
    draft = build_entry(CONTEXT, type=EntryType.ANSWER, body="", payload={"question_no": 7})

    assert draft.payload == {
        "question_no": 7,
        "outcome": "answered",
        "replaced_by": None,
        "relayed_from": None,
        "choice": None,
    }
    assert draft.title == "Answer to TRK-1#7"


def test_an_answer_filed_before_outcomes_is_read_as_answered() -> None:
    """TRK-563: нагрузка `{question_no}` читается `answered` и без заменившего вопроса.

    Запись в базе остаётся как была: правило — в чтении, оно не переписывает данные и не
    правит словарь, который ему дали.
    """
    stored = {"question_no": 7}

    assert read_payload(EntryType.ANSWER, stored) == {
        "question_no": 7,
        "outcome": "answered",
        "replaced_by": None,
        "relayed_from": None,
        "choice": None,
    }
    assert stored == {"question_no": 7}


@pytest.mark.parametrize(
    "stored",
    [
        {
            "question_no": 7,
            "outcome": "answered",
            "replaced_by": None,
            "relayed_from": None,
            "choice": None,
        },
        {
            "question_no": 7,
            "outcome": "answered",
            "replaced_by": None,
            "relayed_from": "owner",
            "choice": "A",
        },
        {
            "question_no": 7,
            "outcome": "withdrawn",
            "replaced_by": None,
            "relayed_from": None,
            "choice": None,
        },
        {
            "question_no": 7,
            "outcome": "replaced",
            "replaced_by": 12,
            "relayed_from": None,
            "choice": None,
        },
    ],
)
def test_an_answer_with_an_outcome_is_read_as_it_was_filed(stored: dict[str, Any]) -> None:
    assert read_payload(EntryType.ANSWER, stored) == stored


def test_the_payload_of_other_types_is_read_as_it_lies() -> None:
    """Правило чтения заведено для ответа и вопроса; чужую нагрузку оно не дополняет."""
    stored = {"query": "x"}

    assert read_payload(EntryType.SUMMARY, stored) == stored
    assert read_payload(EntryType.NOTE, {}) == {}


def test_a_question_filed_before_options_is_read_without_them() -> None:
    """Вопрос без ключа `options` читается с `options: null`; в базе ничего не меняется."""
    stored = {"addressees": ["owner"], "blocking": True}

    assert read_payload(EntryType.QUESTION, stored) == {**stored, "options": None}
    assert stored == {"addressees": ["owner"], "blocking": True}


def test_a_withdrawal_names_its_outcome_in_the_title() -> None:
    draft = build_entry(
        CONTEXT,
        type=EntryType.ANSWER,
        body="Решение принято в TRK-9#4, вопрос больше не нужен",
        payload={"question_no": 7, "outcome": "withdrawn"},
    )

    assert draft.payload == {
        "question_no": 7,
        "outcome": "withdrawn",
        "replaced_by": None,
        "relayed_from": None,
        "choice": None,
    }
    assert draft.title == "Answer to TRK-1#7: withdrawn"


def test_a_replacement_names_the_question_that_replaced_it() -> None:
    draft = build_entry(
        CONTEXT,
        type=EntryType.ANSWER,
        body="Спрашиваю иначе: два варианта",
        payload={"question_no": 7, "outcome": "replaced", "replaced_by": 12},
    )

    assert draft.payload == {
        "question_no": 7,
        "outcome": "replaced",
        "replaced_by": 12,
        "relayed_from": None,
        "choice": None,
    }
    assert draft.title == "Answer to TRK-1#7: replaced by TRK-1#12"


@pytest.mark.parametrize("outcome", ["withdrawn", "replaced"])
@pytest.mark.parametrize("body", ["", "   \n "])
def test_a_withdrawal_or_replacement_without_a_reason_is_refused(outcome: str, body: str) -> None:
    """(г) Причина — тело записи: снятие без неё — вопрос, молча исчезнувший из входящей."""
    payload: dict[str, Any] = {"question_no": 7, "outcome": outcome}
    if outcome == "replaced":
        payload["replaced_by"] = 9
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(CONTEXT, type=EntryType.ANSWER, body=body, payload=payload)

    assert error.value.details["fields"] == [
        {"field": "body", "reason": "required", "required_for": outcome}
    ]


def test_a_replacement_without_the_replacing_question_is_refused() -> None:
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(
            CONTEXT,
            type=EntryType.ANSWER,
            body="Причина",
            payload={"question_no": 7, "outcome": "replaced"},
        )

    assert error.value.details["fields"] == [
        {"field": "replaced_by", "reason": "required", "required_for": "replaced"}
    ]


@pytest.mark.parametrize("outcome", [None, "answered", "withdrawn"])
def test_the_replacing_question_is_refused_with_any_other_outcome(outcome: str | None) -> None:
    payload: dict[str, Any] = {"question_no": 7, "replaced_by": 9}
    if outcome is not None:
        payload["outcome"] = outcome
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(CONTEXT, type=EntryType.ANSWER, body="Причина", payload=payload)

    assert error.value.details["fields"] == [
        {
            "field": "replaced_by",
            "reason": "not_allowed",
            "required_for": "replaced",
            "got": outcome or "answered",
        }
    ]


@pytest.mark.parametrize("replaced_by", [7, 3])
def test_the_replacing_question_comes_after_the_withdrawn_one(replaced_by: int) -> None:
    """Сам себя вопрос не заменяет, и более ранний вопрос — тоже: он уже стоял в деле."""
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(
            CONTEXT,
            type=EntryType.ANSWER,
            body="Причина",
            payload={"question_no": 7, "outcome": "replaced", "replaced_by": replaced_by},
        )

    assert error.value.details["fields"] == [
        {
            "field": "replaced_by",
            "reason": "not_after_question",
            "question_no": 7,
            "got": replaced_by,
        }
    ]


def test_an_outcome_outside_the_three_values_is_refused_with_all_problems_at_once() -> None:
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(
            CONTEXT,
            type=EntryType.ANSWER,
            body="",
            payload={"question_no": 0, "outcome": "superseded"},
        )

    assert problems(error) == {"question_no": "out_of_range", "outcome": "not_allowed"}
    outcome = next(p for p in error.value.details["fields"] if p["field"] == "outcome")
    assert outcome["allowed"] == ["answered", "withdrawn", "replaced"]


def test_an_outcome_outside_the_four_values_is_refused() -> None:
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(CONTEXT, type=EntryType.VERDICT, payload={"check_no": 1, "outcome": "maybe"})

    assert problems(error) == {"outcome": "not_allowed"}
    assert error.value.details["fields"][0]["allowed"] == [
        "passed",
        "partial",
        "unverifiable",
        "failed",
    ]


@pytest.mark.parametrize("outcome", ["partial", "unverifiable"])
def test_an_outcome_not_in_full_needs_evidence(outcome: str) -> None:
    """У `partial` и `unverifiable` доказательство — тело записи — обязательно (TRK-561)."""
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(
            CONTEXT, type=EntryType.VERDICT, body="  ", payload={"check_no": 1, "outcome": outcome}
        )

    assert error.value.details["fields"] == [
        {"field": "evidence", "reason": "required", "required_for": outcome}
    ]
    filed = build_entry(
        CONTEXT, type=EntryType.VERDICT, body="half", payload={"check_no": 1, "outcome": outcome}
    )
    assert filed.title == f"Verdict on check 1: {outcome}"


def test_passed_and_failed_keep_evidence_optional() -> None:
    """Прежние исходы не меняются: пустое доказательство у них по-прежнему законно."""
    for outcome in ("passed", "failed"):
        filed = build_entry(
            CONTEXT, type=EntryType.VERDICT, payload={"check_no": 1, "outcome": outcome}
        )
        assert filed.body == ""


def test_a_payload_field_of_another_type_is_refused_rather_than_dropped() -> None:
    """Молча выброшенное поле означало бы, что агент считает записанным то, чего нет."""
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(CONTEXT, type=EntryType.NOTE, title="Заметка", payload={"check_no": 1})

    assert problems(error) == {"check_no": "not_allowed"}


# --- Ссылки -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("TRK-42", TaskRef(key="TRK-42")),
        ("trk-42", TaskRef(key="TRK-42")),
        ("TRK-42#12", EntryRef(key="TRK-42", no=12)),
        ("https://example.com/a#b", None),
        ("mailto:a@b.c", None),
        ("file:///tmp/x.md", None),
    ],
)
def test_a_reference_is_either_a_tracker_address_or_an_outside_one(
    ref: str, expected: TaskRef | EntryRef | None
) -> None:
    assert parse_ref(ref) == expected


@pytest.mark.parametrize(
    "ref",
    ["7", "#7", "запись 7", "docs/x.md", "README#usage", "commit 4f2553c", "C:", "https:", "C:\\x"],
)
def test_a_string_that_is_neither_tracker_reference_nor_url_is_refused(ref: str) -> None:
    with pytest.raises(FieldProblem) as problem:
        parse_ref(ref)

    assert problem.value.details["reason"] == "not_a_reference"


@pytest.mark.parametrize("ref", ["TRK-42#0", "TRK-42#абв", "TRK-42#007"])
def test_a_near_miss_reference_is_refused_rather_than_taken_for_an_address(ref: str) -> None:
    """Иначе опечатка в ссылке молча становится непроверяемым адресом."""
    with pytest.raises(FieldProblem) as problem:
        parse_ref(ref)

    assert problem.value.details["reason"] == "malformed_entry_ref"


def test_tracker_references_are_stored_canonically_and_deduplicated() -> None:
    draft = build_entry(
        CONTEXT,
        type=EntryType.NOTE,
        title="Заметка",
        refs=["trk-42#7", "TRK-42#7", "https://example.com"],
    )

    assert draft.refs == ["TRK-42#7", "https://example.com"]
    assert draft.tracker_refs == (EntryRef(key="TRK-42", no=7),)


# --- Заголовок ----------------------------------------------------------------------


def test_a_titled_type_requires_a_title() -> None:
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(CONTEXT, type=EntryType.NOTE, title="   ")

    assert problems(error) == {"title": "required"}


def test_a_title_is_one_line() -> None:
    with pytest.raises(EntryFieldsInvalidError) as error:
        build_entry(CONTEXT, type=EntryType.FINDING, title="Первая строка\nи вторая")

    assert problems(error) == {"title": "multiline_not_allowed"}


def test_a_summary_title_falls_back_to_the_whole_text_when_it_has_no_line() -> None:
    """Текст из одних переводов строки формально непуст, а заголовку нужно хоть что-то."""
    assert summary_title("\n\n") == ""


# --- Ответ со слов человека (TRK-711) --------------------------------------------------


def test_an_answer_relayed_from_a_human_carries_the_canonical_name() -> None:
    """Имя приводится к каноническому виду реестра; ключ лежит в нагрузке всегда."""
    draft = build_entry(
        CONTEXT,
        type=EntryType.ANSWER,
        body="да",
        payload={"question_no": 7, "relayed_from": "  Owner "},
    )

    assert draft.payload["relayed_from"] == "owner"


@pytest.mark.parametrize("outcome", ["withdrawn", "replaced"])
def test_relayed_from_is_refused_with_an_outcome_other_than_answered(outcome: str) -> None:
    """Снятие и замена — слова самого агента: чьих-то слов в них нет."""
    payload: dict[str, Any] = {"question_no": 7, "outcome": outcome, "relayed_from": "owner"}
    if outcome == "replaced":
        payload["replaced_by"] = 9

    with pytest.raises(EntryFieldsInvalidError) as raised:
        build_entry(CONTEXT, type=EntryType.ANSWER, body="почему", payload=payload)

    assert "relayed_from" in str(raised.value.details)


@pytest.mark.parametrize("value", [5, "  "])
def test_relayed_from_takes_only_a_non_empty_string(value: Any) -> None:
    with pytest.raises(EntryFieldsInvalidError):
        build_entry(
            CONTEXT,
            type=EntryType.ANSWER,
            body="да",
            payload={"question_no": 7, "relayed_from": value},
        )
