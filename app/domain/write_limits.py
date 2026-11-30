"""Мягкие пределы длины полей, которые агент пишет через MCP (решение `TRK/mcp#89`).

Предел поля — пара чисел. `soft` (S) агент видит до записи: в описании поля и в
`maxLength` схемы. `hard` (H = ⌊1,1·S⌋) — граница, за которой сервер ничего не пишет.
Между ними запись ложится целиком, а ответ несёт пометку `over_limit`: поле, длина,
предел S и превышение. Выше H — отказ `entry_fields_invalid` с причиной `too_long`.
Поля-идентификаторы и поля формата (ссылка, метка варианта, `choice`) имеют точный
предел: `soft == hard`, зоны нет.

Числа живут здесь, в одном месте (TRK#218): описания полей берут их отсюда, а не
переписывают. Где длину уже держит хранение (колонка `entries.title` — 255), H взят из
константы хранения, а S задан отдельно и проверяется тестом на равенство
⌊1,1·S⌋ == H: миграции нет.

Пределы REST и интерфейса человека не меняются: их держат константы `app/domain/case.py`.
Эти пределы проверяет только путь MCP, до записи, и не вызывает REST.

Как пользоваться: инструмент заводит `WriteLimits`, проверяет каждое записываемое поле
методами `text`, `exact`, `count` и зовёт `finish`. Тот бросает отказ со всеми
полями сразу, а без отказа возвращает пометки для ответа.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from app.domain.case import (
    MAX_ENTRY_TITLE_LENGTH,
    MAX_OPTION_LABEL_LENGTH,
    MAX_REFS,
)
from app.domain.errors import EntryFieldsInvalidError
from app.domain.fields import FieldProblems
from app.domain.tasks import MAX_TITLE_LENGTH

#: Доля запаса сверх видимого предела: 10 %, целыми числами (11/10), чтобы не считать
#: дробями.
ZONE_NUMERATOR = 11
ZONE_DENOMINATOR = 10

#: Причина отказа выше H.
TOO_LONG = "too_long"
#: Причина отказа у списка длиннее предела.
TOO_MANY = "too_many"


def hard_limit(soft: int) -> int:
    """H = ⌊1,1·S⌋."""
    return soft * ZONE_NUMERATOR // ZONE_DENOMINATOR


@dataclass(frozen=True, slots=True)
class TextLimit:
    """Предел одного текстового поля: видимый `soft` и граница отказа `hard`."""

    soft: int
    hard: int

    @classmethod
    def zone(cls, soft: int) -> TextLimit:
        """Предел с зоной в 10 %: H = ⌊1,1·S⌋."""
        return cls(soft=soft, hard=hard_limit(soft))

    @classmethod
    def exact(cls, limit: int) -> TextLimit:
        """Точный предел, зоны нет."""
        return cls(soft=limit, hard=limit)

    @property
    def has_zone(self) -> bool:
        return self.hard > self.soft


# --- Числа по полям (TRK-872#16, #17) -----------------------------------------------

#: Заголовок записи: H — колонка `entries.title` (255), S = 232 (⌊255/1,1⌋ = 231, но
#: ⌊1,1·232⌋ = 255, и 232 — наибольшее S с этим H).
ENTRY_TITLE = TextLimit(soft=232, hard=MAX_ENTRY_TITLE_LENGTH)
#: Тело записи: `add_entry`, `add_project_entry`, `answer`, `resolve`, `close_task.entries[]`.
ENTRY_BODY = TextLimit.zone(6_000)
#: Тело вопроса `ask`.
QUESTION_BODY = TextLimit.zone(3_500)
#: Текст варианта ответа.
OPTION_TEXT = TextLimit.zone(250)
#: Части сводки.
SUMMARY_DONE = TextLimit.zone(2_000)
SUMMARY_REMAINING = TextLimit.zone(1_000)
SUMMARY_BLOCKERS = TextLimit.zone(500)
SUMMARY_NEXT_STEP = TextLimit.zone(600)
SUMMARY_UNMEASURED = TextLimit.zone(1_000)
#: Основания вердикта.
VERDICT_EVIDENCE = TextLimit.zone(1_500)
#: Части заключения обсуждения.
CONCLUSION_DECIDED = TextLimit.zone(2_000)
CONCLUSION_SUPERSEDED = TextLimit.zone(1_000)
CONCLUSION_OPEN = TextLimit.zone(1_000)

# --- Задачи, реестры, связи и файлы (TRK-874, TRK-872#16, #17) -----------------------
#
# Тексты задачи вместе дают в бюджет `get_task` не больше 13 271 знака: сумму H стережёт
# `tests/test_mcp_task_write_limits.py`.

#: Название задачи, проекта и области: H — колонка (255), S = 232.
TASK_TITLE = TextLimit(soft=232, hard=MAX_TITLE_LENGTH)
PROJECT_TITLE = TextLimit(soft=232, hard=MAX_TITLE_LENGTH)
#: Разделы задачи.
TASK_DESCRIPTION = TextLimit.zone(1_400)
TASK_GOAL = TextLimit.zone(750)
TASK_CONTEXT = TextLimit.zone(4_800)
TASK_CONSTRAINTS = TextLimit.zone(1_300)
TASK_OUTPUT = TextLimit.zone(1_150)
#: Одна проверка и все проверки задачи вместе (сумма длин после `strip`).
TASK_CHECK = TextLimit.zone(600)
TASK_CHECKS_TOTAL = TextLimit.zone(2_400)
#: Число проверок задачи: точный предел.
MAX_TASK_CHECKS = 10
#: Причина перехода, переноса, архива, возврата и атрибута.
REASON = TextLimit.zone(500)
#: Описание проекта и области: H — проверка хранения (320), S = 291.
PROJECT_DESCRIPTION = TextLimit.zone(291)
#: Причина `see_also`: H — проверка хранения (200), S = 182.
SEE_ALSO_REASON = TextLimit.zone(182)
#: Значение атрибута: H = 1 000 общий с REST. ⌊1,1·909⌋ = 999, а S = 910 дало бы 1 001,
#: поэтому H задан явно, как у заголовка записи (TRK-872#16).
ATTRIBUTE_VALUE = TextLimit(soft=909, hard=1_000)
#: Описание участника.
PARTICIPANT_DESCRIPTION = TextLimit.zone(1_000)
#: Фильтры `delete_files`: точный предел.
FILE_FILTER = TextLimit.exact(255)

#: Точные пределы полей-идентификаторов и формата.
REFERENCE = TextLimit.exact(300)
OPTION_LABEL = TextLimit.exact(MAX_OPTION_LABEL_LENGTH)
CHOICE = TextLimit.exact(32)
RELAYED_FROM = TextLimit.exact(64)
#: Число ссылок записи.
MAX_REFERENCES = MAX_REFS


@dataclass(frozen=True, slots=True)
class OverLimit:
    """Пометка о записанном: поле вылезло за S, но не за H."""

    field: str
    length: int
    limit: int

    @property
    def over(self) -> int:
        """На сколько знаков длина больше S."""
        return self.length - self.limit


class WriteLimits:
    """Накопитель проверки пределов одного вызова: отказ — со всеми полями сразу."""

    __slots__ = ("_marks", "_problems")

    def __init__(self) -> None:
        self._marks: list[OverLimit] = []
        self._problems = FieldProblems()

    def text(self, field: str, value: Any, limit: TextLimit) -> None:
        """Проверяет текст: до S — ничего, до H — пометка, выше H — замечание `too_long`.

        Длина — после `strip`, как её меряет домен: пробелы по краям не хранятся. Не
        строку не трогает: форму поля проверяет домен.
        """
        if not isinstance(value, str):
            return
        length = len(value.strip())
        if length > limit.hard:
            self._problems.add(field, TOO_LONG, got=length, max=limit.hard, limit=limit.soft)
        elif length > limit.soft:
            self._marks.append(OverLimit(field=field, length=length, limit=limit.soft))

    def texts(self, field: str, values: Iterable[Any] | None, limit: TextLimit) -> None:
        """Проверяет каждый элемент списка текстов; поле называется `field[<номер с 0>]`."""
        for index, value in enumerate(values or ()):
            self.text(f"{field}[{index}]", value, limit)

    def references(self, values: Iterable[Any] | None, *, field: str = "refs") -> None:
        """Ссылки записи: не больше `MAX_REFERENCES`, каждая не длиннее `REFERENCE`."""
        items = list(values or ())
        if len(items) > MAX_REFERENCES:
            self._problems.add(field, TOO_MANY, got=len(items), max=MAX_REFERENCES)
        self.texts(field, items, REFERENCE)

    def count(self, field: str, got: int, maximum: int) -> None:
        """Число элементов списка: больше `maximum` — замечание `too_many`."""
        if got > maximum:
            self._problems.add(field, TOO_MANY, got=got, max=maximum)

    def finish(self, *, key: str) -> tuple[OverLimit, ...]:
        """Бросает `entry_fields_invalid` с замечаниями, если они есть, иначе отдаёт пометки.

        `key` — ключ задачи, проекта, области или обсуждения, куда пишут: им отказ
        называет адрес, как отказы домена.
        """
        self._problems.raise_as(EntryFieldsInvalidError, key=key)
        return tuple(self._marks)
