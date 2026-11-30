"""Аргументы записи дела, общие для нескольких инструментов: поля записи без нагрузки,
фильтры чтения, части сводки, исход проверки.

Их же берут `close_task` — поля его вложенных моделей объявлены теми же аннотациями — и
`wait_journal` (`EntryTypesArg`): описание поля одно на весь сервер. Тело, ссылки и
фильтры чтения общие у дела задачи и дела проекта.
"""

from typing import Annotated, Literal

from pydantic import Field

from app.db.pagination import MAX_PAGE_SIZE, MIN_PAGE_SIZE
from app.domain import write_limits as limits
from app.domain.case import HEADING_PAGE_LIMIT, EntryType
from app.domain.entry_search import ENTRY_EXAMPLES
from app.mcp.arguments import text_field
from app.mcp.enums import EntryTypeSchema, VerdictOutcomeSchema

EntryBodyArg = Annotated[
    str,
    text_field(
        "Entry body in markdown, stored and returned as is. It holds what a successor "
        "needs to continue; file contents and long outputs stay outside it, "
        "represented by a pointer and the gist",
        limits.ENTRY_BODY,
    ),
]

QuestionBodyArg = Annotated[
    str,
    text_field(
        "Question body in markdown, stored and returned as is: the context the addressee "
        "needs to answer",
        limits.QUESTION_BODY,
    ),
]

#: Описание ссылок записи — одно на все инструменты; `add_project_entry` дописывает к нему
#: подъём черновика, а не пересказывает своими словами.
ENTRY_REFS_DESCRIPTION = (
    "References: task entries `TRK-42#12`, project entries `TRK#7`, area entries "
    "`TRK/promotion#3`, discussion entries `TRK~7#3`, tasks `TRK-7`, or a URL with a "
    "scheme (`https://…`, `file://…`). Anything else (`7`, `#7`, `docs/x.md`) is refused "
    "with `entry_fields_invalid`, as is an entry, task or project that does not exist; "
    "URLs are not checked. Up to "
    f"{limits.MAX_REFERENCES} references, each up to {limits.REFERENCE.soft} characters; "
    "more or longer is refused with `too_many` or `too_long`"
)

#: Элемент списка ссылок: предел длины в схеме у элемента, число элементов — у списка.
RefItem = Annotated[str, Field(json_schema_extra={"maxLength": limits.REFERENCE.soft})]
REFS_SCHEMA_EXTRA = {"maxItems": limits.MAX_REFERENCES}

EntryRefsArg = Annotated[
    list[RefItem] | None,
    Field(
        description=ENTRY_REFS_DESCRIPTION,
        examples=[["TRK-42#12"]],
        json_schema_extra=REFS_SCHEMA_EXTRA,
    ),
]

#: Типы, которые подшивает `add_entry`, — те, у которых нет нагрузки. Структурные записи
#: идут своими инструментами: у сводки, вопроса, ответа и вердикта нагрузка есть, и
#: принимать её свободным словарём значило бы отдать проверку формы агенту.
#:
#: Набор объявлен `Literal` прямо в аннотации, а не проверкой в теле инструмента: агент
#: видит допустимые значения в самой схеме и не узнаёт о них из отказа.
#:
#: Описание поля — правила выбора типа из таблицы TRK-141 (4.1, 3.5, 4.2, 4.3, 8.6, 8.7):
#: у записи без нагрузки выбор типа и есть решение агента, и других мест для него нет.
EntryTypeArg = Annotated[
    Literal[
        EntryType.DECISION,
        EntryType.ATTEMPT,
        EntryType.FINDING,
        EntryType.ARTIFACT,
        EntryType.REMARK,
        EntryType.ACCEPTANCE,
        EntryType.NOTE,
    ],
    Field(
        description=(
            "What the entry records:\n"
            "- `decision` — an option chosen among several, with the reason; a choice "
            "that outlives the task and that other tasks are to follow is a project or "
            "area decision: filed by `add_project_entry` for a task without code in a "
            "branch, and here with `draft_for` for a task whose code is still in a branch;\n"
            "- `attempt` — something tried and how it ended, failed attempts included;\n"
            "- `finding` — an established fact with its source, including what was "
            "learned from reading;\n"
            "- `artifact` — a pointer to a result;\n"
            "- `remark` — a claim that finished work of a task came out wrong, written "
            "from the side of whoever needs the result; the task's assignee resolves it "
            "with `resolve`. A remark on a closed task is accepted: the case grows, the "
            "task stays as it is. An observation about the caller's own task is a "
            "`finding`, not a `remark`. A remark filed after a `warning` clears it;\n"
            "- `acceptance` — the gap named by an open `warning` is accepted, which clears "
            "it; refused with `warning_not_open` without one, and with "
            "`acceptance_by_closer` from the signature that closed the task;\n"
            "- `note` — an entry that fits none of the types above"
        )
    ),
]

EntryFilesArg = Annotated[
    list[str] | None,
    Field(
        description=(
            "Ids of files the entry attaches, up to 10, in the order shown. A missing file "
            "is refused with `file_not_found`, a deleted one with `file_deleted`"
        )
    ),
]

DraftForArg = Annotated[
    str | None,
    Field(
        description=(
            "Makes a `decision` or `finding` a draft: knowledge of a task whose code is "
            "still in a branch, addressed to the case it belongs to once the code is "
            "merged — the task's project key (`TRK`) or the address of one of its areas that "
            "is not archived (`TRK/mcp`). The draft is lifted by an entry of that case "
            "naming it in `refs` (`add_project_entry`); until then it counts toward the task's "
            "`open_drafts`. Another project, an unknown or archived area, or another entry "
            "type is refused with `entry_fields_invalid`, the reason and the allowed "
            "addresses in `details`"
        )
    ),
]

EntryTitleArg = Annotated[
    str,
    text_field(
        "Entry title: its line in the case list and in `last_entries` of `get_task`. It states "
        "what happened, not how",
        limits.ENTRY_TITLE,
    ),
]

VerdictOutcomeArg = Annotated[
    VerdictOutcomeSchema,
    Field(
        description=(
            "Outcome of the check:\n"
            "- `passed` — ran as written, expected result in full; evidence naming "
            "something not done, a substitute or a red run is not `passed`;\n"
            "- `partial` — ran as written, part of the expected result; `evidence` names "
            "the missing part;\n"
            "- `unverifiable` — cannot run as written (object or environment out of reach, "
            "requirements changed); `evidence` names why and what ran instead;\n"
            "- `failed` — ran as written, expected result absent.\n"
            "An empty `evidence` with `partial` or `unverifiable` is refused with "
            "`entry_fields_invalid`"
        )
    ),
]

EntryTypesArg = Annotated[
    list[EntryTypeSchema] | None, Field(description="Only entries of these types")
]

EntryNosArg = Annotated[list[int] | None, Field(description="Only entries with these numbers")]

AfterNoArg = Annotated[
    int | None, Field(description="Only entries filed after the entry with this number")
]

BodyFromArg = Annotated[
    int,
    Field(
        ge=0,
        description=(
            "Characters to skip at the start of every body shown: `0` from the start. A "
            "body longer than "
            f"{limits.ENTRY_BODY.hard} characters comes cut, with `body_truncated` and "
            "`body_length`; the next part is the entry's `no` in `nos` with `body_from` set "
            "to the characters already read"
        ),
    ),
]

AttributeArg = Annotated[
    str | None,
    Field(
        description=(
            "Only entries about the attribute with this name: `attribute_created`, "
            "`attribute_changed`, `attribute_removed`; matching ignores case"
        ),
        examples=["repo"],
    ),
]

SummaryDoneArg = Annotated[
    str,
    text_field(
        "What was done since the previous summary, with references to artifacts. Its "
        "first line becomes the entry title in the case list: one sentence about "
        "what happened; a longer line is cut at a word boundary",
        limits.SUMMARY_DONE,
    ),
]

SummaryRemainingArg = Annotated[
    str, text_field("What remains before the task is done", limits.SUMMARY_REMAINING)
]


SummaryBlockersArg = Annotated[
    str,
    text_field(
        "What stands in the way, or `nothing`. In a summary before a wait in `open` it "
        "names what is awaited, from whom, and its carrier: a question in a discussion "
        "or `blocked_by`",
        limits.SUMMARY_BLOCKERS,
    ),
]

SummaryNextStepArg = Annotated[
    str,
    text_field(
        "The one concrete action a successor starts with. In a summary before a wait "
        "in `open` it is the action taken once the awaited arrives. A doubt about a "
        "decision or a result is recorded here, as what to look at and why, rather "
        "than as a verdict",
        limits.SUMMARY_NEXT_STEP,
    ),
]

SummaryUnmeasuredArg = Annotated[
    str,
    text_field(
        "Which part of the task's goal no review check measured, and which risks the "
        "author considers theoretical: what was done but not proven, what was run by "
        "hand instead of a check, where a conclusion rests on similarity rather than "
        "measurement. A verdict answers its check, not the goal. `nothing` is a "
        "valid value when the checks covered the whole goal",
        limits.SUMMARY_UNMEASURED,
    ),
]

CheckNoArg = Annotated[
    int,
    Field(
        description=(
            "Number of the review check in the task's list, from 1; a number outside the "
            "list is refused with `entry_fields_invalid`"
        )
    ),
]

EvidenceArg = Annotated[
    str,
    text_field(
        "What was run for the check as written and what it showed: the command, its "
        "output, a link to the material",
        limits.VERDICT_EVIDENCE,
    ),
]

InForceArg = Annotated[
    bool | None,
    Field(
        description=(
            "`true`: only the decisions and findings in force; `false`: only those out of "
            "force: superseded, and decisions a human rejected or removed. Entries without a "
            "status — other types and every entry of a discussion's case — match neither"
        )
    ),
]

# `min_length` здесь, вопреки правилу `app/mcp/arguments.py` «границы — домену»: пустая
# подстрока входит в любой текст, и отбор молча стал бы «всё дело». Тот же порог у `text`
# поиска задач в REST (`app/api/schemas/search.py`) и у `text` чтения дела в REST.
EntryTextArg = Annotated[
    str | None,
    Field(
        min_length=1,
        description="Only entries whose title or body contains this substring, ignoring case",
    ),
]


# --- Окно чтения дела (TRK-877) -----------------------------------------------------------

#: Описание `query` записей дела: язык `search_tasks`, свои поля. Примеры берутся из
#: `ENTRY_EXAMPLES` и прогоняются разбором в тесте.
ENTRY_QUERY_DESCRIPTION = (
    "Selection of entries in the language of `search_tasks`, with the fields of an entry: "
    "`type` (`=`, `!=`, `in`), `author` (adds `~`), `no` (adds `>`, `>=`, `<`, `<=`), `at`, "
    "the time filed, ISO 8601 in quotes (`=`, `!=`, `>`, `>=`, `<`, `<=`), `text`, a "
    "substring of title or body (`~`, `!~`), and `in_force` (`true` or `false`, in a project's "
    "or an area's case only). Conditions join with `and`, `or` and parentheses. Examples: "
    + "; ".join(f"`{example}`" for example in ENTRY_EXAMPLES)
    + ". Joined by `and` with the other filters of the call"
)

EntryQueryArg = Annotated[
    str | None,
    Field(description=ENTRY_QUERY_DESCRIPTION),
]

OrderArg = Annotated[
    Literal["asc", "desc"],
    Field(
        description=(
            "`asc` (default): from the oldest entry to the newest; `desc`: from the newest. "
            "A `cursor` belongs to the `order` it came with"
        )
    ),
]

PageArg = Annotated[
    Literal["first", "last"],
    Field(
        description=(
            "`first` (default) starts at the beginning in the chosen order; `last` starts at "
            "its end, so with `limit` N it is the last N entries. Ignored with `cursor`"
        )
    ),
]


def _limit_description(largest: int, *, budget: bool) -> str:
    """Описание `limit` метода: наибольшее число названо, сверх него `invalid_page_size`."""
    shortened = (
        "A page is filled by characters, so it may hold fewer: `limit` is the upper bound. "
        if budget
        else "A page holds exactly `limit` rows unless the selection ends. "
    )
    return (
        f"Most entries on the page, from {MIN_PAGE_SIZE} to {largest}; more is refused "
        f"with `invalid_page_size` and `max` in `details`. {shortened}Without a value, the "
        "installation's default"
    )


#: Метод с телами записей: страница набирается по бюджету знаков.
BodiesLimitArg = Annotated[
    int | None, Field(description=_limit_description(MAX_PAGE_SIZE, budget=True))
]

#: Опись: строк на странице не больше `HEADING_PAGE_LIMIT`.
HeadingsLimitArg = Annotated[
    int | None, Field(description=_limit_description(HEADING_PAGE_LIMIT, budget=False))
]


WindowCursorArg = Annotated[
    str | None,
    Field(
        description=(
            "`next_cursor` or `prev_cursor` of a page of the same call; without it, the page "
            "that `page` names"
        )
    ),
]
