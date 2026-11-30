"""Инструмент `close_discussion`: итог и закрытие обсуждения одной транзакцией."""

from collections.abc import Iterable

from pydantic import Field

from app.domain import write_limits as limits
from app.mcp.arguments import DiscussionAddressArg, IdempotencyKeyArg
from app.mcp.idempotency import Once
from app.mcp.tools.discussions.arguments import (
    ConclusionDecidedArg,
    ConclusionOpenArg,
    ConclusionSupersededArg,
)
from app.mcp.toolset import FILING, Toolset
from app.mcp.views import OverLimitMarked, over_limit_views
from app.services import discussions as discussions_service
from app.services.discussions import DiscussionClosure


# Ответ закрытия: чем стало обсуждение и номера подшитых записей. Номерами, а не формой
# записи, как у `close_task`: обе записи — итог и `closed` — подшивает трекер по
# присланному, их адрес — адрес обсуждения и номер, а форма записи в схеме ответа стоила
# бы ещё ≈ 100 токенов в каждом подключении (замер — дело TRK-671).
class ClosedDiscussionView(OverLimitMarked):
    """Closed discussion: address, new status and the entries the call filed."""

    discussion: str
    status: str = Field(description="`closed`")
    entries: list[int] = Field(description="Numbers of the conclusion and of `closed`")


def closed_discussion(
    closure: DiscussionClosure, *, over_limit: Iterable[limits.OverLimit] = ()
) -> ClosedDiscussionView:
    """Ответ закрытия: адрес, статус и номера записей — итог, затем `closed`."""
    return ClosedDiscussionView(
        discussion=closure.discussion.address,
        status=closure.discussion.status.value,
        entries=[item.no for item in closure.entries],
        over_limit=over_limit_views(over_limit),
    )


def register(tools: Toolset) -> None:
    """Объявляет `close_discussion`."""
    runtime = tools.runtime

    @tools.tool(title="Close discussion", annotations=FILING, creating=True)
    async def close_discussion(
        key: DiscussionAddressArg,
        decided: ConclusionDecidedArg,
        superseded: ConclusionSupersededArg,
        open: ConclusionOpenArg,
        idempotency_key: IdempotencyKeyArg = None,
    ) -> ClosedDiscussionView:
        """Closes a discussion: files the final conclusion and the service entry `closed`
        and moves it to `closed` atomically; no other call closes a discussion.

        A question with no answer refuses it with `discussion_has_open_questions`, the
        question addresses in `details.questions`; an empty conclusion part with
        `entry_fields_invalid`. A closed discussion never reopens: any entry, attaching
        or detaching answers `discussion_closed`, and a further question on the topic
        opens a new discussion that names this one in `refs`.

        Its attached tasks stay attached. While a discussion is open, closing or
        cancelling a task attached to it is refused with `task_has_open_discussions`.
        """
        async with runtime.call() as (session, actor):
            discussion = await discussions_service.get_discussion(session, key)
            check = limits.WriteLimits()
            check.text("decided", decided, limits.CONCLUSION_DECIDED)
            check.text("superseded", superseded, limits.CONCLUSION_SUPERSEDED)
            check.text("open", open, limits.CONCLUSION_OPEN)
            marks = check.finish(key=discussion.address)

            async def close() -> ClosedDiscussionView:
                closure = await discussions_service.close_discussion(
                    session,
                    discussion,
                    actor=actor,
                    decided=decided,
                    superseded=superseded,
                    open=open,
                )
                return closed_discussion(closure, over_limit=marks)

            return await Once.of(close_discussion, session, actor, idempotency_key).run(
                result=ClosedDiscussionView,
                request={
                    "discussion": discussion.address,
                    "decided": decided,
                    "superseded": superseded,
                    "open": open,
                },
                build=close,
            )
