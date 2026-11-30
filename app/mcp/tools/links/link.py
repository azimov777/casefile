"""Инструмент `link`: связь двух задач и `link_added` в обоих делах — или привязка задачи
к обсуждению (`attached`) и `attached` в обоих делах — или связь двух областей `see_also`
с причиной и `link_added` в делах обеих областей."""

from collections.abc import Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain import write_limits as limits
from app.domain.areas import is_area_address
from app.domain.errors import InvalidLinkKindError, LinkReasonNotAllowedError
from app.domain.links import LinkKind
from app.mcp.arguments import IdempotencyKeyArg
from app.mcp.enums import LinkToolKind
from app.mcp.idempotency import Once
from app.mcp.tools.links.arguments import LinkKeyArg, LinkKindArg, OtherTaskKeyArg, ReasonArg
from app.mcp.tools.links.views import LinkAddedView
from app.mcp.toolset import FILING, Toolset
from app.mcp.views import over_limit_views
from app.services import area_links as area_links_service
from app.services import areas as areas_service
from app.services import case as case_service
from app.services import discussions as discussions_service
from app.services import links as links_service
from app.services import tasks as tasks_service
from app.services.auth import Actor


def register(tools: Toolset) -> None:
    """Объявляет `link`."""
    runtime = tools.runtime

    @tools.tool(title="Link tasks or areas", annotations=FILING, creating=True)
    async def link(
        key: LinkKeyArg,
        kind: LinkKindArg,
        other: OtherTaskKeyArg,
        reason: ReasonArg = None,
        idempotency_key: IdempotencyKeyArg = None,
    ) -> LinkAddedView:
        """Links two tasks and files `link_added` in both cases.

        `kind` is the role of `key`: `blocks` means `key` blocks `other`, and the card
        of `other` shows the link as `blocked_by`. A link is stored once: the same link
        from the other side is refused with `link_exists`, like a repeat. A link closing
        a cycle is refused with `link_cycle_detected`, a link of a task to itself with
        `link_self_not_allowed`.

        `parent` and `child` set the hierarchy, shown by `get_task` as the field `parent`
        and the children by status in `state.children`; `list_task_links` lists every link of a
        task. A task has one parent: a second
        one is refused with `task_has_parent`, the current parent named in
        `details.parent`.

        An open blocker counts in `state.blockers` of the blocked task and keeps it
        out of `in_progress` with `task_blocked`.

        A closed task (`done`, `cancelled`) accepts only `relates`, the link to a
        continuation grown from it; `parent` and `blocks` on it are refused with
        `task_closed`. Only a link shows the lineage on the cards of both tasks: a key
        mentioned in an entry body or in `refs` does not.

        `attached` attaches the task to the discussion `other` and files `attached` in
        both cases: the task depends on its outcome, shown in the `discussions` of
        `get_task`. A repeat is refused with `discussion_task_exists`, a closed task with
        `task_closed`, a closed discussion with `discussion_closed`.

        Areas are linked by `see_also` alone: whoever works in the area `key` also reads
        `other`, and `reason` says why. `link_added` goes to both area cases. A reason sent
        for a task is refused with `link_reason_not_allowed`.
        """
        async with runtime.call() as (session, actor):
            if is_area_address(key):
                return await _link_areas(
                    link, session, actor, idempotency_key, key, kind, other, reason
                )
            if kind is LinkToolKind.SEE_ALSO:
                raise InvalidLinkKindError(
                    details={"kind": kind.value, "allowed": [k.value for k in LinkKind]}
                )
            if reason is not None:
                raise LinkReasonNotAllowedError(details={"kind": kind.value})
            # Ключи разрешаются до занятия ключа идемпотентности: вызов, отклонённый до
            # работы, не должен его тратить.
            task = await tasks_service.get_task(session, key)
            if kind is LinkToolKind.ATTACHED:
                discussion = await discussions_service.get_discussion(session, other)

                async def attach() -> LinkAddedView:
                    await discussions_service.attach_task(session, discussion, task, actor=actor)
                    entry = await case_service.latest_entry_no(session, task, actor=actor)
                    other_entry = await case_service.latest_discussion_entry_no(session, discussion)
                    return LinkAddedView(key=task.key, entry=entry, other_entry=other_entry)

                return await Once.of(link, session, actor, idempotency_key).run(
                    result=LinkAddedView,
                    request={"task": task.key, "kind": kind, "other": discussion.address},
                    build=attach,
                )
            other_task = await tasks_service.get_task(session, other)

            async def add() -> LinkAddedView:
                await links_service.add_link(
                    session, task, other_task, actor=actor, kind=LinkKind(kind)
                )
                # Номера читаются из обоих дел, а не протаскиваются через `add_link`
                # (`TRK/mcp#28`): под общей блокировкой изменений последняя
                # запись каждого дела — только что подшитый `link_added`.
                entry = await case_service.latest_entry_no(session, task, actor=actor)
                other_entry = await case_service.latest_entry_no(session, other_task, actor=actor)
                return LinkAddedView(key=task.key, entry=entry, other_entry=other_entry)

            return await Once.of(link, session, actor, idempotency_key).run(
                result=LinkAddedView,
                request={"task": task.key, "kind": kind, "other": other_task.key},
                build=add,
            )


async def _link_areas(
    tool: Callable[..., Any],
    session: AsyncSession,
    actor: Actor,
    idempotency_key: str | None,
    key: str,
    kind: LinkToolKind,
    other: str,
    reason: str | None,
) -> LinkAddedView:
    """`link` двух областей: вид только `see_also`, причина обязательна."""
    if kind is not LinkToolKind.SEE_ALSO:
        raise InvalidLinkKindError(
            details={"kind": kind.value, "allowed": [LinkToolKind.SEE_ALSO.value]}
        )
    source = await areas_service.get_area(session, key)
    target = await areas_service.get_area(session, other)
    check = limits.WriteLimits()
    check.text("reason", reason, limits.SEE_ALSO_REASON)
    marks = over_limit_views(check.finish(key=source.address))

    async def add() -> LinkAddedView:
        await area_links_service.add_area_link(session, source, target, actor=actor, reason=reason)
        entry = await case_service.latest_area_entry_no(session, source)
        other_entry = await case_service.latest_area_entry_no(session, target)
        return LinkAddedView(
            key=source.address, entry=entry, other_entry=other_entry, over_limit=marks
        )

    return await Once.of(tool, session, actor, idempotency_key).run(
        result=LinkAddedView,
        request={
            "area": source.address,
            "kind": kind,
            "other": target.address,
            "reason": reason,
        },
        build=add,
    )
