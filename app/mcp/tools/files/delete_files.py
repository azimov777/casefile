"""Инструмент `delete_files`: стереть все файлы под отбор, подтвердив их число."""

from typing import Annotated

from pydantic import BaseModel, Field

from app.domain import write_limits as limits
from app.mcp.tools.files.list_files import ProjectFilterArg, QueryArg, TypeFilterArg
from app.mcp.toolset import DESTRUCTIVE, Toolset
from app.services import files as files_service

ExpectedCountArg = Annotated[
    int,
    Field(
        ge=0,
        description=(
            "How many files the filter matches, as `list_files` with the same filter shows; "
            "any other number is refused with `file_count_mismatch` and nothing is deleted"
        ),
    ),
]
UnopenedOnlyArg = Annotated[
    bool, Field(description="Only images with the `unopened` mark (not opened for the term)")
]


class DeletedFilesView(BaseModel):
    """How many files the call erased: a number, whatever their count."""

    deleted: int = Field(description="Number of files erased; equals `expected_count`")


def register(tools: Toolset) -> None:
    """Объявляет `delete_files`."""
    runtime = tools.runtime

    @tools.tool(title="Delete files", annotations=DESTRUCTIVE)
    async def delete_files(
        expected_count: ExpectedCountArg,
        project: ProjectFilterArg = None,
        query: QueryArg = None,
        mime_type: TypeFilterArg = None,
        unopened: UnopenedOnlyArg = False,
    ) -> DeletedFilesView:
        """Erases the bytes of every live file the filter picks and keeps their tombstones.
        Without a filter that is every file of the installation. Count the picked files
        with `list_files` first: the call deletes only when `expected_count` equals them. The
        answer is the number deleted; tombstones are read by `list_files` with
        `include_deleted`.
        """
        async with runtime.call() as (session, actor):
            check = limits.WriteLimits()
            check.text("query", query, limits.FILE_FILTER)
            check.text("mime_type", mime_type, limits.FILE_FILTER)
            check.finish(key="files")
            cards = await files_service.delete_matching(
                session,
                actor=actor,
                expected_count=expected_count,
                project=project,
                query=query,
                mime_type=mime_type,
                unopened=unopened,
            )
            return DeletedFilesView(deleted=len(cards))
