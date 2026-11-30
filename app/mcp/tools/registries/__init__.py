"""Инструменты по реестрам: проекты, их области и участники.

Чтение — часть рабочего цикла: без списка проектов агент с
чистым контекстом не найдёт, где вообще лежат задачи, без описания проекта не знает
общего контекста его задач, без реестра участников ему некому адресовать вопрос.
Запись (проекты, участники, архивирование) открыта любому агенту: наборов доступа нет
(TRK-471).

Выпуска токенов здесь нет и не будет: выдача доступов остаётся за человеком и идёт
только через REST (TRK#79).

Модуль на инструмент; общее для нескольких — `arguments.py` и `views.py`.
"""

from collections.abc import Sequence
from types import ModuleType

from app.mcp.tools.registries import (
    archive_project,
    create_project,
    get_project,
    list_areas,
    list_attributes,
    list_participants,
    list_projects,
    register_participant,
    remove_attribute,
    restore_project,
    set_attribute,
    update_participant,
    update_project,
)
from app.mcp.toolset import Toolset

#: Инструменты группы: модуль на инструмент, в порядке `tools/list`.
TOOLS: Sequence[ModuleType] = (
    get_project,
    list_attributes,
    list_projects,
    list_areas,
    list_participants,
    create_project,
    update_project,
    archive_project,
    restore_project,
    set_attribute,
    remove_attribute,
    register_participant,
    update_participant,
)


def register(tools: Toolset) -> None:
    """Объявляет инструменты группы по порядку `TOOLS`."""
    for tool in TOOLS:
        tool.register(tools)
