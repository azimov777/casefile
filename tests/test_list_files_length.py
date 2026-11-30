"""Граница страницы `list_files` по пределам кода (TRK-810): карточка на пределах, W = 35 000."""

import json
from datetime import UTC, datetime

from app.mcp.tools.files.list_files import MAX_FILES_PAGE
from app.mcp.tools.files.views import FileCardView
from app.mcp.views import page

W = 35_000
MOMENT = datetime(2026, 11, 29, 21, 54, 5, 12411, tzinfo=UTC)
BIG = 999_999_999


def _size(data: object) -> int:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return len(text.encode("utf-16-le")) // 2


def test_a_full_page_of_list_files_stays_under_the_limit() -> None:
    """Имя и тип по 255, подписи по 64, все метки заполнены: страница — не длиннее W."""
    row = FileCardView(
        id="0" * 36,
        name="я" * 255,
        mime_type="я" * 255,
        size_bytes=BIG,
        deleted_at=MOMENT,
        sha256="f" * 64,
        project="P" * 16,
        added_by="a" * 64,
        added_at=MOMENT,
        replaced_at=MOMENT,
        last_opened_at=MOMENT,
        deleted_by="a" * 64,
        unopened=True,
        entries=BIG,
        tasks=BIG,
    )
    cursor = "c" * 170
    length = _size(page([row] * MAX_FILES_PAGE, next_cursor=cursor).model_dump(mode="json"))
    extra = _size(page([row] * (MAX_FILES_PAGE + 1), next_cursor=cursor).model_dump(mode="json"))
    print(f"LIST_FILES_PAGE rows={MAX_FILES_PAGE} total={length} next={extra}")
    assert length <= W < extra
