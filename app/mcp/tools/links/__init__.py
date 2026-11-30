"""Инструменты по связям: поставить и снять.

Обе задачи разрешаются здесь, а не в сценарии: модуль связей намеренно не импортирует
сценарии задач, иначе зависимость стала бы кольцевой (`app/services/links.py`). Ровно то
же самое делает роутер REST — и это не дублирование логики, а разрешение адреса, которое
у каждого интерфейса своё.

Связи читает `list_task_links`; `get_task` называет их число (TRK-859): перечень внутри
ответа о задаче рос бы без границы, а название другой задачи решает, какую открывать.

Модуль на инструмент; аргументы и ответ, общие для `link` и `unlink`, — `arguments.py` и
`views.py`.
"""

from collections.abc import Sequence
from types import ModuleType

from app.mcp.tools.links import link, list_see_also, list_task_links, unlink
from app.mcp.toolset import Toolset

#: Инструменты группы: модуль на инструмент, в порядке `tools/list`.
TOOLS: Sequence[ModuleType] = (
    link,
    unlink,
    list_task_links,
    list_see_also,
)


def register(tools: Toolset) -> None:
    """Объявляет инструменты группы по порядку `TOOLS`."""
    for tool in TOOLS:
        tool.register(tools)
