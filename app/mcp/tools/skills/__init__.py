"""Инструменты скилов: список и чтение тех же скилов, что отдаёт расширение SEP-2640.

Каталог один — `skill_catalog()` из `app/mcp/skills.py`; своего чтения `skills/` у
инструментов нет. Новый скил в папке `skills/` появляется в обоих инструментах без правки
кода. Скилы только читаются (TRK-817#14).
"""

from collections.abc import Sequence
from types import ModuleType

from app.mcp.tools.skills import get_skill, list_skills
from app.mcp.toolset import Toolset

#: Инструменты группы: модуль на инструмент, в порядке `tools/list`.
TOOLS: Sequence[ModuleType] = (list_skills, get_skill)


def register(tools: Toolset) -> None:
    """Объявляет инструменты группы по порядку `TOOLS`."""
    for tool in TOOLS:
        tool.register(tools)
