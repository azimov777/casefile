"""Части итога, общие для `add_conclusion` и `close_discussion`: решено, заменено, открыто.

Описание части одно на оба инструмента, как у частей сводки (`app/mcp/tools/case/
arguments.py`): вторая копия разошлась бы с первой при первой правке. Пустую часть
отвергает домен (`entry_fields_invalid` с именем поля), а не схема — по правилу
`app/mcp/arguments.py` «границы — домену».
"""

from typing import Annotated

from app.domain import write_limits as limits
from app.mcp.arguments import text_field

ConclusionDecidedArg = Annotated[
    str,
    text_field(
        "What is decided, each line with a reference to the entry it follows from "
        "(`TRK~7#4`), or `nothing`. Its first line becomes the entry title",
        limits.CONCLUSION_DECIDED,
    ),
]

ConclusionSupersededArg = Annotated[
    str,
    text_field(
        "Which earlier decision, of this discussion or elsewhere, a later answer "
        "replaced, with references to both, or `nothing`",
        limits.CONCLUSION_SUPERSEDED,
    ),
]

ConclusionOpenArg = Annotated[
    str,
    text_field("What is still undecided, with references, or `nothing`", limits.CONCLUSION_OPEN),
]
