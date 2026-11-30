"""Названия целей ссылок записей дела: задача, запись, обсуждение — одним запросом на вид.

Ссылка хранится строкой (`TRK-42#12`, `TRK#7`, `TRK/mcp#3`, `TRK~7#3`), её цель читатель без
названия не понимает. Здесь по набору разобранных ссылок берутся названия целей: запрос на
каждый вид цели, а не на каждую ссылку (TRK-868). Закрытые агенту проекты отсекает вызывающий:
сюда приходят только ссылки, которые можно назвать.
"""

from collections.abc import Collection

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.area import Area
from app.db.models.discussion import Discussion
from app.db.models.entry import Entry
from app.db.models.project import Project
from app.db.repositories.tasks import TaskRepository
from app.domain.case import (
    AreaEntryRef,
    DiscussionEntryRef,
    DiscussionRef,
    EntryRef,
    ProjectEntryRef,
    TaskRef,
    TrackerRef,
)


async def titles_of(
    session: AsyncSession, refs: Collection[TrackerRef], *, closed: frozenset[str] = frozenset()
) -> dict[TrackerRef, str]:
    """Название цели каждой ссылки, которую база знает; ссылка на то, чего нет, в словарь не входит.

    `closed` — ключи проектов, закрытых вызывающему: задача, которая теперь лежит в таком
    проекте, названия не получает, под каким бы ключом на неё ни ссылались."""
    found: dict[TrackerRef, str] = {}
    tasks = TaskRepository(session)

    task_keys = {ref.key for ref in refs if isinstance(ref, TaskRef | EntryRef)}
    by_key = await tasks.get_by_keys(sorted(task_keys)) if task_keys else {}
    by_key = {key: task for key, task in by_key.items() if task.project.key not in closed}
    for ref in refs:
        if isinstance(ref, TaskRef) and ref.key in by_key:
            found[ref] = by_key[ref.key].title

    task_entries = {ref for ref in refs if isinstance(ref, EntryRef) and ref.key in by_key}
    if task_entries:
        pairs = {(by_key[ref.key].id, ref.no) for ref in task_entries}
        rows = await session.execute(
            select(Entry.task_id, Entry.no, Entry.title).where(
                tuple_(Entry.task_id, Entry.no).in_(sorted(pairs))
            )
        )
        got = {(task_id, no): title for task_id, no, title in rows}
        for ref in task_entries:
            title = got.get((by_key[ref.key].id, ref.no))
            if title is not None:
                found[ref] = title

    project_entries = {ref for ref in refs if isinstance(ref, ProjectEntryRef)}
    if project_entries:
        rows = await session.execute(
            select(Project.key, Entry.no, Entry.title)
            .join(Project, Project.id == Entry.project_id)
            .where(
                tuple_(Project.key, Entry.no).in_(
                    sorted({(ref.key, ref.no) for ref in project_entries})
                )
            )
        )
        got = {(key, no): title for key, no, title in rows}
        for ref in project_entries:
            if (title := got.get((ref.key, ref.no))) is not None:
                found[ref] = title

    area_entries = {ref for ref in refs if isinstance(ref, AreaEntryRef)}
    if area_entries:
        rows = await session.execute(
            select(Project.key, Area.key, Entry.no, Entry.title)
            .join(Area, Area.id == Entry.area_id)
            .join(Project, Project.id == Area.project_id)
            .where(
                tuple_(Project.key, Area.key, Entry.no).in_(
                    sorted({(ref.project_key, ref.area_key, ref.no) for ref in area_entries})
                )
            )
        )
        got = {(project, area, no): title for project, area, no, title in rows}
        for ref in area_entries:
            if (title := got.get((ref.project_key, ref.area_key, ref.no))) is not None:
                found[ref] = title

    discussions = {ref for ref in refs if isinstance(ref, DiscussionRef)}
    if discussions:
        rows = await session.execute(
            select(Project.key, Discussion.number, Discussion.title)
            .join(Project, Project.id == Discussion.project_id)
            .where(
                tuple_(Project.key, Discussion.number).in_(
                    sorted({(ref.project_key, ref.number) for ref in discussions})
                )
            )
        )
        got = {(key, number): title for key, number, title in rows}
        for ref in discussions:
            if (title := got.get((ref.project_key, ref.number))) is not None:
                found[ref] = title

    discussion_entries = {ref for ref in refs if isinstance(ref, DiscussionEntryRef)}
    if discussion_entries:
        rows = await session.execute(
            select(Project.key, Discussion.number, Entry.no, Entry.title)
            .join(Discussion, Discussion.id == Entry.discussion_id)
            .join(Project, Project.id == Discussion.project_id)
            .where(
                tuple_(Project.key, Discussion.number, Entry.no).in_(
                    sorted({(ref.project_key, ref.number, ref.no) for ref in discussion_entries})
                )
            )
        )
        got = {(project, number, no): title for project, number, no, title in rows}
        for ref in discussion_entries:
            if (title := got.get((ref.project_key, ref.number, ref.no))) is not None:
                found[ref] = title
    return found
