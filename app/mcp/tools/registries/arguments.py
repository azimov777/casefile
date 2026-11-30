"""Аргументы, общие для инструментов группы: описание участника (`register_participant`,
`update_participant`), имя атрибута проекта (`set_attribute`, `remove_attribute`) и
причина архивирования (`archive_project`, `restore_project`).
"""

from typing import Annotated

from pydantic import Field

from app.domain import write_limits as limits
from app.mcp.arguments import text_field

ParticipantDescriptionArg = Annotated[
    str,
    text_field(
        "Who the participant is: all that a reader of a case learns about the author of an entry",
        limits.PARTICIPANT_DESCRIPTION,
    ),
]

AttributeNameArg = Annotated[
    str,
    Field(
        description=(
            "Attribute name: Latin letters, digits, `_` and `-`, up to 64 characters "
            "(`invalid_attribute_name` otherwise). Matching ignores case"
        ),
        json_schema_extra={"maxLength": 64},
    ),
]

ProjectReasonArg = Annotated[
    str,
    text_field(
        "Why it is archived or restored; a blank one is refused with "
        "`project_reason_required` or `area_reason_required`. Filed in the "
        "`archived` or `restored` entry of its case",
        limits.REASON,
    ),
]
