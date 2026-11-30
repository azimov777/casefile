"""Инструмент `read_project_entries`: тела записей дела проекта, области или обсуждения по
номерам, типам, имени атрибута, статусу, подстроке и «после»."""

from app.db.models.area import Area
from app.db.models.discussion import Discussion
from app.db.models.entry import Entry
from app.domain.discussions import is_discussion_address
from app.mcp.arguments import CaseAddressArg
from app.mcp.tools.case.arguments import (
    AfterNoArg,
    AttributeArg,
    BodiesLimitArg,
    BodyFromArg,
    EntryNosArg,
    EntryQueryArg,
    EntryTextArg,
    EntryTypesArg,
    InForceArg,
    OrderArg,
    PageArg,
    WindowCursorArg,
)
from app.mcp.tools.case.case_pages import WINDOW_RESERVE
from app.mcp.tools.case.entry_pages import EntryPageView, fit_entries
from app.mcp.tools.case.views import EntryView, entry
from app.mcp.toolset import READ_ONLY, Toolset
from app.mcp.views import WindowView, position_fields
from app.services import areas as areas_service
from app.services import case as case_service
from app.services import case_window
from app.services import discussions as discussions_service
from app.services import files as files_service
from app.services.decisions import CaseOwner


def register(tools: Toolset) -> None:
    """Объявляет `read_project_entries`."""
    runtime = tools.runtime

    @tools.tool(title="Read project entries", annotations=READ_ONLY)
    async def read_project_entries(
        key: CaseAddressArg,
        nos: EntryNosArg = None,
        types: EntryTypesArg = None,
        attribute: AttributeArg = None,
        text: EntryTextArg = None,
        in_force: InForceArg = None,
        after_no: AfterNoArg = None,
        query: EntryQueryArg = None,
        order: OrderArg = "asc",
        page: PageArg = "first",
        body_from: BodyFromArg = 0,
        limit: BodiesLimitArg = None,
        cursor: WindowCursorArg = None,
    ) -> WindowView[EntryPageView]:
        """Returns the entry bodies of a project's, area's or discussion's case, payload
        included, ordered by entry number.

        A project's or area's case holds decisions, findings, artifacts and notes about
        its owner, and the tracker's own entries about its card; a discussion's case
        holds its questions, answers, notes, conclusions and the tracker's entries on
        attaching, detaching and closing. Filters combine with
        `and`, as in `read_entries`. `attribute` gives one attribute's history:
        `attribute_created`, `attribute_changed`, `attribute_removed` entries with that
        name; `text` finds a substring in titles and bodies. Only titles, without bodies,
        come from `list_project_entries`.

        Decisions and findings of a project's or an area's case carry `status` and
        `superseded_by` on every read, numbers included; `superseded_by` is the direct
        successor's number. A decision with status `rejected` or `removed` was withdrawn by
        a human and has no successor (`superseded_by` is null); it is not in force.

        The references of an entry come with the titles of their targets, and the page
        ends by size with `next_cursor`, a cut body is finished by `body_from`, as in
        `read_entries`.
        """
        async with runtime.call() as (session, actor):
            if is_discussion_address(key):
                discussion = await discussions_service.get_discussion(session, key)
                case_owner: CaseOwner | Discussion = discussion
                address = discussion.address
            else:
                case_owner = await areas_service.get_owner(session, key)
                address = key
            request = case_window.window(
                kind="read_project_entries",
                owner=address,
                order=order,
                start=page,
                cursor=cursor,
                size=await tools.page_limit(session, limit),
                query=query,
                nos=nos,
                types=types,
                attribute=attribute,
                text=text,
                in_force=in_force,
                after_no=after_no,
            )
            found = await case_window.owner_window(
                session,
                case_owner,
                actor=actor,
                request=request,
                query=query,
                nos=nos,
                types=types,
                attribute=attribute,
                text=text,
                in_force=in_force,
                after_no=after_no,
            )
            attached = await files_service.entry_attachments(session, found.items)
            titles = await case_service.entry_ref_titles(session, found.items, actor=actor)

            def make(item: Entry) -> EntryView:
                if isinstance(case_owner, Discussion):
                    return entry(
                        item,
                        discussion=case_owner.address,
                        titles=titles,
                        files=attached.get(item.id),
                    )
                standing = found.standings.get(item.no)
                if isinstance(case_owner, Area):
                    return entry(
                        item,
                        area=case_owner.address,
                        standing=standing,
                        titles=titles,
                        files=attached.get(item.id),
                    )
                return entry(
                    item,
                    project_key=case_owner.key,
                    standing=standing,
                    titles=titles,
                    files=attached.get(item.id),
                )

            shown, _ = fit_entries(
                found.items,
                make,
                body_from=body_from,
                reserve=WINDOW_RESERVE,
                newest=request.trim_head,
            )
            place = await case_window.position(
                session, found.conditions, request, [view.no for view in shown]
            )
            return WindowView[EntryPageView](items=shown, **position_fields(place))
