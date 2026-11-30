"""Короткие ответы записи в реестры: ключ проекта и имя участника без эха присланного,
итог архивирования проекта."""

from collections.abc import Iterable
from datetime import datetime

from pydantic import Field

from app.db.models.area import Area
from app.db.models.entry import Entry
from app.db.models.participant import Participant
from app.db.models.project import Project
from app.domain.write_limits import OverLimit
from app.mcp.views import OverLimitMarked, over_limit_views


# Ответ `create_project`/`update_project`: только ключ, без эха названия и описания.
#
# `create_project` канонизирует регистр — это единственное, чего вызывающий не мог
# знать заранее. `update_project` ключ не меняет вовсе, но повторяет его по тому же
# правилу, что и `MutationView`: ответ должен читаться сам по себе. Название и
# описание вызывающий прислал сам; итог, если нужен, отдаёт `get_project` (TRK-144).
class ProjectKeyView(OverLimitMarked):
    """Project key or area address in its stored form; the project or area in
    full is returned by `get_project`.
    """

    key: str


def project_key(item: Project | Area, *, over_limit: Iterable[OverLimit] = ()) -> ProjectKeyView:
    """Ответ `create_project`/`update_project`: ключ проекта или адрес
    области, без эха названия и описания."""
    return ProjectKeyView(
        key=item.address if isinstance(item, Area) else item.key,
        over_limit=over_limit_views(over_limit),
    )


# Ответ `register_participant`/`update_participant`: только имя, без эха рода и описания.
#
# `register_participant` канонизирует регистр — единственное новое здесь. `name` у
# правки не меняется вовсе, но остаётся в ответе по тому же правилу, что и ключ у
# `MutationView`: ответ должен читаться сам по себе. Род и описание вызывающий
# прислал сам; реестр целиком, если нужен итог, отдаёт `list_participants` (TRK-144).
class ParticipantNameView(OverLimitMarked):
    """Participant name in its stored, lower-case form; the registry is returned by
    `list_participants`.
    """

    name: str


def participant_name(
    item: Participant, *, over_limit: Iterable[OverLimit] = ()
) -> ParticipantNameView:
    """Ответ `register_participant`/`update_participant`: только имя, без эха рода и описания."""
    return ParticipantNameView(name=item.name, over_limit=over_limit_views(over_limit))


# Ответ `archive_project`/`restore_project`: ключ, итоговое время архивирования и номер
# подшитой записи — по тому же правилу, что `MutationView`: что стало и где это в деле.
class ProjectArchiveView(OverLimitMarked):
    """Project or area after archiving or restoring, by the entry that records it;
    the entry in full is returned by `read_project_entries`.
    """

    key: str
    archived_at: datetime | None = Field(
        description="When it was archived; `null` once it is restored"
    )
    no: int = Field(description="Number of the `archived` or `restored` entry in its case")


def project_archive(
    item: Project | Area, entry: Entry, *, over_limit: Iterable[OverLimit] = ()
) -> ProjectArchiveView:
    """Ответ `archive_project`/`restore_project` — у проекта и у области."""
    return ProjectArchiveView(
        key=item.address if isinstance(item, Area) else item.key,
        archived_at=item.archived_at,
        no=entry.no,
        over_limit=over_limit_views(over_limit),
    )
