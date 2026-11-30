"""Инструмент `update_task`: частичная правка задачи.

## Частичное изменение — вложенная модель

У инструмента нет способа отличить пропущенный аргумент от `null`, если у параметра есть
значение по умолчанию (`TRK/mcp#6`). Поэтому изменения задачи приезжают объектом
`changes`, поля которого объявлены через `unset_field`, а `model_dump(exclude_unset=True)`
отдаёт ровно переданные ключи. Без этого правка тегов каждый раз снимала бы исполнителя,
а снять его было бы нечем.
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.sentinels import unset_field
from app.db.models.task import Task
from app.domain import write_limits as limits
from app.domain.tasks import (
    FIRST_CHECK_NUMBER,
    MAX_ASSIGNEE_LENGTH,
    MAX_TEXT_LENGTH,
    CheckEdit,
    TaskField,
    TextReplace,
)
from app.mcp.arguments import TaskKeyArg, limit_phrase, text_field
from app.mcp.enums import TaskPrioritySchema
from app.mcp.tools.tasks.arguments import AREA_RULE, DECISIONS_RULE, NOT_BEFORE_RULE
from app.mcp.tools.tasks.views import MutationView, mutation
from app.mcp.toolset import IDEMPOTENT_TASK_UPDATE, Toolset
from app.services import tasks as tasks_service

VersionArg = Annotated[
    int | None,
    Field(
        description=(
            "Task version read earlier. When given and the task has changed since, the "
            "call is refused with `version_conflict` instead of overwriting the other "
            "change; when left out, the edit applies on top of the current version"
        )
    ),
]


class CheckEditArg(BaseModel):
    """Rewrite of one check: its number and new text."""

    model_config = ConfigDict(extra="forbid")

    no: int = Field(
        ge=FIRST_CHECK_NUMBER,
        description="Number of the check in the current list, from 1",
    )
    text: str = text_field("New wording of this check", limits.TASK_CHECK, min_length=1)


class ReplaceArg(BaseModel):
    """Replacement of one fragment of a text field."""

    model_config = ConfigDict(extra="forbid")

    field: Literal["title", "description", "goal", "context", "constraints", "output"]
    old: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH, description="Fragment to replace")
    new: str = Field(
        max_length=MAX_TEXT_LENGTH,
        description=(
            "Text in its place; empty removes the fragment. The field as it stands after "
            "the replacement is held to its own limit"
        ),
    )


CheckItem = Annotated[str, Field(json_schema_extra={"maxLength": limits.TASK_CHECK.soft})]


def extra(limit: limits.TextLimit) -> dict[str, int]:
    """`maxLength` схемы поля: S, без проверки pydantic (зону и отказ держит сервер)."""
    return {"maxLength": limit.soft}


# Поле задачи -> предел текста. Их же проверяет и `replace`: поле после замены.
TEXT_LIMITS = {
    "title": limits.TASK_TITLE,
    "description": limits.TASK_DESCRIPTION,
    "goal": limits.TASK_GOAL,
    "context": limits.TASK_CONTEXT,
    "constraints": limits.TASK_CONSTRAINTS,
    "output": limits.TASK_OUTPUT,
}


def _limit_checks(check: limits.WriteLimits, task: Task, given: dict[str, Any]) -> None:
    """Проверяет итог каждого присланного текстового поля и проверок: после `replace` и
    `check` — поле или список целиком, каким он станет."""
    for name, limit in TEXT_LIMITS.items():
        if name in given:
            check.text(f"changes.{name}", given[name], limit)
    replaced = given.get("replace")
    if replaced is not None:
        current = getattr(task, replaced["field"])
        # Не ровно одно вхождение — отказ домена с его кодом, длину считать нечего.
        if current.count(replaced["old"]) == 1:
            result = current.replace(replaced["old"], replaced["new"], 1)
            check.text(f"changes.{replaced['field']}", result, TEXT_LIMITS[replaced["field"]])
    checks: list[Any] | None = None
    if "checks" in given:
        checks = given["checks"]
        check.count("changes.checks", len(checks), limits.MAX_TASK_CHECKS)
        check.texts("changes.checks", checks, limits.TASK_CHECK)
    edited = given.get("check")
    if edited is not None:
        check.text("changes.check.text", edited["text"], limits.TASK_CHECK)
        position = edited["no"] - FIRST_CHECK_NUMBER
        if 0 <= position < len(task.checks):
            checks = [*task.checks[:position], edited["text"], *task.checks[position + 1 :]]
    if checks is not None:
        total = "".join(item.strip() for item in checks if isinstance(item, str))
        check.text("changes.checks", total, limits.TASK_CHECKS_TOTAL)


# `null` осмыслен только у `assignee`, `area` и `not_before`: он снимает значение. У
# остальных полей `null` смысла не имеет, и схема его не пропустит. Статуса здесь нет — он меняется
# `transition`; ключа нет — он меняется только переносом (`move_task`).
class TaskChanges(BaseModel):
    """Fields to change; a field left out stays as it is. Title, description, sections
    and checks are editable only in `backlog`; elsewhere they are refused with
    `task_field_locked`. Checks of a task that has ever entered `in_progress` are not
    editable at all: `task_checks_frozen`.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = unset_field(
        description=f"Task title; {limit_phrase(limits.TASK_TITLE)}",
        json_schema_extra=extra(limits.TASK_TITLE),
    )
    description: str = unset_field(
        description=f"Task description; {limit_phrase(limits.TASK_DESCRIPTION)}",
        json_schema_extra=extra(limits.TASK_DESCRIPTION),
    )
    goal: str = unset_field(
        description=f"Section `goal`; {limit_phrase(limits.TASK_GOAL)}",
        json_schema_extra=extra(limits.TASK_GOAL),
    )
    context: str = unset_field(
        description=f"Section `context`; {limit_phrase(limits.TASK_CONTEXT)}",
        json_schema_extra=extra(limits.TASK_CONTEXT),
    )
    constraints: str = unset_field(
        description=f"Section `constraints`; {limit_phrase(limits.TASK_CONSTRAINTS)}",
        json_schema_extra=extra(limits.TASK_CONSTRAINTS),
    )
    output: str = unset_field(
        description=f"Section `output`; {limit_phrase(limits.TASK_OUTPUT)}",
        json_schema_extra=extra(limits.TASK_OUTPUT),
    )
    checks: list[CheckItem] = unset_field(
        description=(
            "All review checks as a list: changes their composition — a check added, "
            "removed or moved. Refused with `task_checks_frozen` once the task has "
            f"entered `in_progress`. Up to {limits.MAX_TASK_CHECKS} checks (`too_many`), "
            "limits of one check and of all together as in `check` and `create_task`"
        ),
        json_schema_extra={"maxItems": limits.MAX_TASK_CHECKS},
    )
    check: CheckEditArg = unset_field(
        description=(
            "Rewrites one check in place; the other checks stay byte for byte, and the "
            "`section_changed` entry names the check number. Refused together with "
            "`checks` (`task_fields_invalid`); refused with `task_checks_frozen` once the "
            "task has entered `in_progress`"
        )
    )
    assignee: str | None = unset_field(
        description=(
            f"Participant name or temporary agent label, up to {MAX_ASSIGNEE_LENGTH} "
            "characters; `null` clears it. The name is "
            "compared with the caller's signature regardless of case, and every session "
            "signed with that name counts as the assignee. Replacing another "
            "participant's name takes the task over from them: the tracker accepts it, "
            "files `assignee_changed` and informs no one"
        ),
        json_schema_extra={"maxLength": MAX_ASSIGNEE_LENGTH},
    )
    priority: TaskPrioritySchema = unset_field(description="Task priority")
    area: str | None = unset_field(
        description=(
            f"{AREA_RULE}; the area can be changed but not taken off: `null` is refused with "
            "`area_required`"
        ),
    )
    not_before: str | None = unset_field(
        description=(
            f"{NOT_BEFORE_RULE}. Editable in any status but `done` and `cancelled`; on a "
            "task in `in_progress` it holds from the next entry. `null` clears it, and "
            "every change files `field_changed`"
        ),
    )
    decisions: list[str] = unset_field(
        description=(
            "The whole new list, editable in any status but `done` and `cancelled`. "
            + DECISIONS_RULE
            + ". A reference already in the field stays there after its decision is "
            "superseded, rejected or removed"
        ),
        examples=[["TRK#15"]],
    )
    replace: ReplaceArg = unset_field(
        description=(
            "Replaces one fragment of `field`; `old` occurs in its current text exactly once, "
            "otherwise `task_fields_invalid`. Same rules as the whole field; refused "
            "together with that field"
        )
    )
    decisions_add: list[str] = unset_field(
        description="References added to `decisions` one by one; refused together with `decisions`"
    )
    decisions_remove: list[str] = unset_field(
        description=(
            "References taken off `decisions`; one not there is `task_fields_invalid`. Refused "
            "together with `decisions`"
        )
    )


def register(tools: Toolset) -> None:
    """Объявляет `update_task`."""
    runtime = tools.runtime

    @tools.tool(title="Update task", annotations=IDEMPOTENT_TASK_UPDATE)
    async def update_task(
        key: TaskKeyArg,
        changes: TaskChanges,
        version: VersionArg = None,
    ) -> MutationView:
        """Changes the given fields of a task; fields left out stay as they are.

        Title, description and sections are fixed from `open` on. A task past `backlog`
        has them edited by a return to `backlog` through `transition` with a reason,
        this call, and a move forward again to `open` and `in_progress`. Checks are
        the exception: once a task has entered `in_progress`, they are not edited at
        all (`task_checks_frozen`); a check that cannot be run is closed with the
        outcome `unverifiable`, not rewritten.

        Each changed field files `section_changed` or `field_changed`, an assignee
        change files `assignee_changed`. An edit of one check names its number, and the
        earlier verdicts on that check become `outdated`.
        """
        async with runtime.call() as (session, actor):
            task = await tasks_service.get_task(session, key)
            given = changes.model_dump(exclude_unset=True)
            check = limits.WriteLimits()
            _limit_checks(check, task, given)
            marks = check.finish(key=task.key)
            if "replace" in given:
                given["replace"] = TextReplace(
                    field=TaskField(given["replace"]["field"]),
                    old=given["replace"]["old"],
                    new=given["replace"]["new"],
                )
            if "check" in given:
                # Аргумент приезжает словарём, а сценарий ждёт значение домена: перевод
                # стоит здесь, где кончается транспорт.
                given["check"] = CheckEdit(**given["check"])
            changed = await tasks_service.update_task(
                session,
                task,
                actor=actor,
                changes=tasks_service.TaskChanges(**given),
                expected_version=version,
            )
            return mutation(changed, over_limit=marks)
