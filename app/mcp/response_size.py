"""Предел длины ответа инструмента и общая сборка его блоков (TRK-805, программа TRK-804).

## Предел

Ответ инструмента не длиннее `RESPONSE_LIMIT` = 35 000 знаков (слово владельца, TRK~39#6).
Это константа кода, а не настройка установки: клиент Claude Code режет ответ на 25 000
токенов, и запас под него не должен зависеть от того, что поправили в базе.

## Что считается

Ответ несёт два блока: `structuredContent` и текстовый `content[0].text`. Их держит один
предел, поэтому и текст — тот же компактный JSON, что `structuredContent` (TRK~39#7,
вариант В): число действует для любого клиента, а не только для того, что читает один из
блоков. Длина ответа — длина **наибольшего** из блоков, измеренная в единицах UTF-16:
так считает клиент (`TRK/mcp#27`), и для знаков за пределами BMP это больше `len(str)`.

Не считаются блоки `image` (картинка `read_file`) и всё, что не ответ инструмента:
`tools/list`, `instructions`, ресурсы.

## Чем ответ держат в пределе

Модуль даёт меру (`response_length`) и два помощника для инструментов, которые сами
набирают ответ: `fit_within` — сколько строк страницы влезает в бюджет знаков, и
`clip` — обрезка одного длинного значения с признаком. Сам предел сервер не применяет
молча: обрезанный ответ без признака был бы худшим сбоем (агент уверен, что прочитал всё),
поэтому каждый инструмент держит его своей формой ответа, а сплошной тест
(`tests/test_mcp_response_size.py`) стерегёт всех сразу.
"""

from collections.abc import Callable, Sequence
from typing import Any

import pydantic_core
from mcp_types import CallToolResult, ImageContent, TextContent

__all__ = [
    "RESPONSE_LIMIT",
    "clip",
    "compact_json",
    "fit_within",
    "response_length",
    "with_compact_text",
]

#: Предел ответа инструмента, знаков (единиц UTF-16). Не настройка установки.
RESPONSE_LIMIT = 35_000


def compact_json(value: Any) -> str:
    """Значение компактным JSON: без отступов и пробелов, кириллица как есть."""
    return pydantic_core.to_json(value, fallback=str).decode()


def length(text: str) -> int:
    """Длина строки в единицах UTF-16, как её считает клиент."""
    return len(text.encode("utf-16-le")) // 2


def response_length(result: CallToolResult) -> int:
    """Длина ответа: наибольший из его блоков, без картинок.

    Текстовые блоки считаются каждый, `structuredContent` — как компактный JSON.
    """
    sizes = [length(block.text) for block in result.content if isinstance(block, TextContent)]
    if result.structured_content is not None:
        sizes.append(length(compact_json(result.structured_content)))
    return max(sizes, default=0)


def with_compact_text(result: CallToolResult) -> CallToolResult:
    """Текстовый блок ответа с `structuredContent` — тот же компактный JSON (TRK~39#7).

    SDK собирает текст отдельно, с отступом в два пробела (`indent=2`), и он длиннее
    структуры на 6–46 %. Остальные блоки (картинка) остаются как были и стоят после
    текста. Отказ и ответ без структуры не трогаются: там текст и есть ответ.
    """
    if result.is_error or result.structured_content is None:
        return result
    text = TextContent(type="text", text=compact_json(result.structured_content))
    rest = [block for block in result.content if isinstance(block, ImageContent)]
    return result.model_copy(update={"content": [text, *rest]})


def fit_within[T](
    items: Sequence[T], size_of: Callable[[T], int], budget: int = RESPONSE_LIMIT
) -> int:
    """Сколько первых строк влезает в бюджет знаков; не меньше одной, если строки есть.

    Страница набирается до бюджета, а продолжение — курсор на первую невошедшую строку.
    Одна строка, длиннее бюджета, всё равно отдаётся: пустая страница с курсором на ту же
    строку не двигалась бы с места. Такую строку обрезает `clip`.
    """
    used = 0
    for count, item in enumerate(items):
        used += size_of(item)
        if used > budget:
            return max(count, 1)
    return len(items)


def clip(value: str, limit: int) -> tuple[str, bool]:
    """Значение не длиннее `limit` знаков и признак «обрезано»; полная длина — у вызывающего."""
    if length(value) <= limit:
        return value, False
    return value[:limit], True
