"""Инструмент `close_task`: записи, вердикты и финальная сводка и перевод в `done` одной
транзакцией — единственная дверь в `done`.
"""

from collections.abc import Iterable
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain import write_limits as limits
from app.mcp.arguments import IdempotencyKeyArg, TaskKeyArg
from app.mcp.enums import TaskStatusSchema
from app.mcp.idempotency import Once
from app.mcp.tools.case.arguments import (
    CheckNoArg,
    DraftForArg,
    EntryBodyArg,
    EntryRefsArg,
    EntryTitleArg,
    EntryTypeArg,
    EvidenceArg,
    SummaryBlockersArg,
    SummaryDoneArg,
    SummaryNextStepArg,
    SummaryRemainingArg,
    SummaryUnmeasuredArg,
    VerdictOutcomeArg,
)
from app.mcp.tools.case.views import AppendedEntryView, appended_entry
from app.mcp.toolset import FILING, Toolset
from app.mcp.views import OverLimitMarked, over_limit_views
from app.services import case as case_service
from app.services import tasks as tasks_service
from app.services.tasks import TaskClosure


# Поля вложенных моделей объявлены **теми же** аннотациями, что и одиночные аргументы
# подшивающих инструментов: описание у части сводки одно на весь сервер, и второй его
# копии, которая разойдётся с первой, здесь нет.
#
# `unmeasured` обязателен: значение по умолчанию превратило бы «чего не измерили» в
# поле, которое молча опускают ровно в тех делах, где оно и нужно.
class ClosingSummary(BaseModel):
    """Final summary: the four parts of `add_summary` plus `unmeasured`. It takes no
    title: the first line of `done` becomes it.
    """

    model_config = ConfigDict(extra="forbid")

    done: SummaryDoneArg
    remaining: SummaryRemainingArg
    blockers: SummaryBlockersArg
    next_step: SummaryNextStepArg
    unmeasured: SummaryUnmeasuredArg


class ClosingVerdict(BaseModel):
    """Outcome of one review check with its evidence."""

    model_config = ConfigDict(extra="forbid")

    check_no: CheckNoArg
    outcome: VerdictOutcomeArg
    evidence: EvidenceArg = ""


class ClosingEntry(BaseModel):
    """An entry without payload, of the same shape as in `add_entry`."""

    model_config = ConfigDict(extra="forbid")

    type: EntryTypeArg
    title: EntryTitleArg
    body: EntryBodyArg = ""
    refs: EntryRefsArg = None
    draft_for: DraftForArg = None


ClosingSummaryArg = Annotated[
    ClosingSummary,
    Field(
        description=(
            "The summary the task closes with, filed last and reporting the outcome of "
            "the entries and verdicts before it: the first line of `done` states how the "
            "task ended, `remaining` is `nothing` or the key of the task the rest went "
            "to, `next_step` is `no steps` or that key"
        )
    ),
]

ClosingVerdictsArg = Annotated[
    list[ClosingVerdict] | None,
    Field(
        description=(
            "Verdicts filed by this call. The list may be empty: verdicts filed earlier "
            "in the current pass count equally. A refused call files none of them, so a "
            "`failed` verdict sent here leaves no trace in the case, unlike one filed "
            "with `add_verdict`"
        )
    ),
]

ClosingEntriesArg = Annotated[
    list[ClosingEntry] | None,
    Field(
        description=(
            "Entries without payload filed before the verdicts, such as `artifact` pointers "
            "to the result"
        )
    ),
]


# Ответ закрытия: чем стала задача и чем это подшито, без карточки и без записей.
#
# Элемент списка — то же `AppendedEntryView`, каким отвечает подшивающий инструмент,
# поэтому ключ задачи повторяется в каждом: восьмое представление ради двадцати
# сэкономленных байт развело бы две формы одной и той же записи, которые разойдутся
# при первой правке.
#
# Поле, добавленное сюда позже, обязано иметь значение по умолчанию: ответ создающего
# инструмента живёт сутки в ключах идемпотентности, и вчерашнее тело без нового поля
# не поднимется (`TRK/mcp#21`, «Сузить форму ответа создающего инструмента
# можно, расширить — нельзя»).
class ClosedTaskView(OverLimitMarked):
    """Closed task: key, new status and version, and every entry the call filed."""

    key: str
    status: TaskStatusSchema
    version: int
    entries: list[AppendedEntryView] = Field(
        default_factory=list,
        description="Filed entries in filing order, ending with `status_changed`",
    )


def closed_task(
    closure: TaskClosure, *, over_limit: Iterable[limits.OverLimit] = ()
) -> ClosedTaskView:
    """Ответ закрытия: чем стала задача и чем это подшито, без карточки и без записей.

    Записи идут в порядке подшивки и кончаются `status_changed`: то, что задача закрыта,
    — такая же страница дела, как вердикт, и её номер приезжает тем же списком.
    """
    return ClosedTaskView(
        key=closure.task.key,
        status=closure.task.status,
        version=closure.task.version,
        entries=[appended_entry(item, task_key=closure.task.key) for item in closure.entries],
        over_limit=over_limit_views(over_limit),
    )


def _check_limits(
    check: limits.WriteLimits,
    summary: ClosingSummary,
    verdicts: list[ClosingVerdict] | None,
    entries: list[ClosingEntry] | None,
) -> None:
    """Пределы полей закрытия; вложенные поля называются путём: `entries[0].title`."""
    check.text("summary.done", summary.done, limits.SUMMARY_DONE)
    check.text("summary.remaining", summary.remaining, limits.SUMMARY_REMAINING)
    check.text("summary.blockers", summary.blockers, limits.SUMMARY_BLOCKERS)
    check.text("summary.next_step", summary.next_step, limits.SUMMARY_NEXT_STEP)
    check.text("summary.unmeasured", summary.unmeasured, limits.SUMMARY_UNMEASURED)
    for index, verdict in enumerate(verdicts or ()):
        check.text(f"verdicts[{index}].evidence", verdict.evidence, limits.VERDICT_EVIDENCE)
    for index, item in enumerate(entries or ()):
        check.text(f"entries[{index}].title", item.title, limits.ENTRY_TITLE)
        check.text(f"entries[{index}].body", item.body, limits.ENTRY_BODY)
        check.references(item.refs, field=f"entries[{index}].refs")


def _entry_request(entry: ClosingEntry) -> dict[str, Any]:
    """Запись закрытия в отпечатке вызова: адрес подъёма — только присланным.

    Ключ идемпотентности, сохранённый закрытием до черновиков, отвечает на повтор тем же
    отпечатком, а не `idempotency_key_reused`, — как у `add_entry`.
    """
    dumped = entry.model_dump(mode="json")
    if entry.draft_for is None:
        dumped.pop("draft_for")
    return dumped


def register(tools: Toolset) -> None:
    """Объявляет `close_task`."""
    runtime = tools.runtime

    @tools.tool(title="Close task", annotations=FILING, creating=True)
    async def close_task(
        key: TaskKeyArg,
        summary: ClosingSummaryArg,
        verdicts: ClosingVerdictsArg = None,
        entries: ClosingEntriesArg = None,
        idempotency_key: IdempotencyKeyArg = None,
    ) -> ClosedTaskView:
        """Closes a task: files the given entries, then the verdicts, then the final
        summary, and moves the task to `done`, all in one transaction. It is the only
        way into `done`.

        A refusal of any part files nothing and leaves the status as it was. The exit
        conditions are checked after filing: a latest verdict other than `failed` on
        every review check within the current pass (`checks_not_passed`), closed
        children (`task_has_unclosed_children`), closed attached discussions
        (`task_has_open_discussions`), the task in `in_progress`
        (`transition_not_allowed`). An empty summary part is refused with
        `entry_fields_invalid`.

        A latest verdict `partial` or `unverifiable` on any check adds a service entry
        `warning` after the verdicts, naming those checks and outcomes. The task then
        enters `done` with an open `state.warning` (`open_warnings` in
        `search_tasks`) until an `acceptance` or a `remark` is filed after the warning.

        For a parent task the final summary covers the whole work: the children's
        results are in their own closing summaries.

        Tasks this one blocked (`blocks`) lose that blocker, without an entry
        in their cases.
        """
        async with runtime.call() as (session, actor):
            task = await tasks_service.get_task(session, key)
            check = limits.WriteLimits()
            _check_limits(check, summary, verdicts, entries)
            marks = check.finish(key=task.key)

            async def close() -> ClosedTaskView:
                closure = await tasks_service.close_task(
                    session,
                    task,
                    actor=actor,
                    summary=case_service.SummaryFiling(
                        done=summary.done,
                        remaining=summary.remaining,
                        blockers=summary.blockers,
                        next_step=summary.next_step,
                        unmeasured=summary.unmeasured,
                    ),
                    verdicts=[
                        case_service.VerdictFiling(
                            check_no=item.check_no,
                            outcome=item.outcome,
                            evidence=item.evidence,
                        )
                        for item in verdicts or ()
                    ],
                    entries=[
                        case_service.EntryFiling(
                            type=item.type,
                            title=item.title,
                            body=item.body,
                            refs=item.refs or (),
                            draft_for=item.draft_for,
                        )
                        for item in entries or ()
                    ],
                )
                return closed_task(closure, over_limit=marks)

            return await Once.of(close_task, session, actor, idempotency_key).run(
                result=ClosedTaskView,
                request={
                    "task": task.key,
                    "summary": summary,
                    "verdicts": verdicts,
                    "entries": None if entries is None else [_entry_request(e) for e in entries],
                },
                build=close,
            )
