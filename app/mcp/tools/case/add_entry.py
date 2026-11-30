"""Инструмент `add_entry`: запись без нагрузки — решение, попытка, находка, артефакт,
замечание, принятие предупреждения, заметка.
"""

from app.domain import write_limits as limits
from app.mcp.arguments import IdempotencyKeyArg, TaskKeyArg
from app.mcp.idempotency import Once
from app.mcp.tools.case.arguments import (
    DraftForArg,
    EntryBodyArg,
    EntryFilesArg,
    EntryRefsArg,
    EntryTitleArg,
    EntryTypeArg,
)
from app.mcp.tools.case.views import AppendedEntryView, appended_entry
from app.mcp.toolset import FILING, Toolset
from app.services import case as case_service
from app.services import tasks as tasks_service


def register(tools: Toolset) -> None:
    """Объявляет `add_entry`."""
    runtime = tools.runtime

    @tools.tool(title="Add case entry", annotations=FILING, creating=True)
    async def add_entry(
        key: TaskKeyArg,
        type: EntryTypeArg,
        title: EntryTitleArg,
        body: EntryBodyArg = "",
        refs: EntryRefsArg = None,
        draft_for: DraftForArg = None,
        files: EntryFilesArg = None,
        idempotency_key: IdempotencyKeyArg = None,
    ) -> AppendedEntryView:
        """Files an entry without payload: a decision, attempt, finding, artifact, remark,
        acceptance or note.

        Entries are immutable: no call edits or deletes one, and a mistaken entry is
        corrected by a new entry that references it in `refs`. Summaries, questions,
        answers, verdicts and resolutions have their own tools: `add_summary`, `ask`,
        `answer`, `add_verdict`, `resolve`.

        An empty title is refused with `entry_fields_invalid`, which lists the fields.
        """
        async with runtime.call() as (session, actor):
            task = await tasks_service.get_task(session, key)
            check = limits.WriteLimits()
            check.text("title", title, limits.ENTRY_TITLE)
            check.text("body", body, limits.ENTRY_BODY)
            check.references(refs)
            marks = check.finish(key=task.key)

            async def append() -> AppendedEntryView:
                entry = await case_service.add_entry(
                    session,
                    task,
                    actor=actor,
                    type=type,
                    title=title,
                    body=body,
                    refs=refs or (),
                    files=files or (),
                    draft_for=draft_for,
                )
                return appended_entry(entry, task_key=task.key, over_limit=marks)

            request = {"task": task.key, "type": type, "title": title, "body": body, "refs": refs}
            # Адрес подъёма — в отпечатке только присланным: ключ, сохранённый вызовом до
            # черновиков, отвечает на повтор тем же отпечатком, а не `idempotency_key_reused`.
            if draft_for is not None:
                request["draft_for"] = draft_for
            if files:
                request["files"] = files
            return await Once.of(add_entry, session, actor, idempotency_key).run(
                result=AppendedEntryView,
                request=request,
                build=append,
            )
