"""Доменные ошибки — все в одном месте.

Соглашения требуют, чтобы доменные коды перечислялись в одном файле, а не заводились
по месту возникновения: когда фронтенду понадобится список кодов, его можно прочитать
целиком, а не собирать по репозиторию. Каждая следующая задача дописывает сюда свои.

Базовые семейства (`not_found`, `conflict`, `validation_error`, ...) живут в
`app/core/errors.py`; здесь только их наследники со своим стабильным кодом.

В списке фундамент (участники, токены, метка временного агента, проекты), задача с
переходами (задача 22), дело — записи агента, обязательная сводка, вердикты
(задача 23), связи между задачами (задача 24) — и отбор задач: разбор языка запросов,
имена полей, операторы и значения (задача 25).

Исключение из правила одно и оно осознанное: ошибка, описывающая не предметную
область, а механизм (недоступна база, испорчен курсор), живёт рядом с этим механизмом.
"""

from app.core.errors import (
    AppError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    TooManyRequestsError,
    UnauthorizedError,
    ValidationError,
)

# --- Участники ------------------------------------------------------------------


class ParticipantNotFoundError(NotFoundError):
    """Участника с таким именем или идентификатором нет."""

    code = "participant_not_found"
    message = "Participant not found"


class ParticipantNameTakenError(ConflictError):
    """Имя участника уже занято: имена уникальны без учёта регистра."""

    code = "participant_name_taken"
    message = "Participant name is already taken"


class InvalidParticipantNameError(ValidationError):
    """Имя участника не соответствует шаблону."""

    code = "invalid_participant_name"
    message = "Participant name is invalid"


# --- Автор действия -------------------------------------------------------------


class ActorLabelRequiredError(UnauthorizedError):
    """Общий агентский токен пришёл без метки временного агента.

    Токен без участника не называет автора сам: подписью становится заголовок
    `X-Actor-Label`. Без него запрос нельзя приписать никому, поэтому это отказ в
    аутентификации, а не ошибка формы запроса — самого действия трекер даже не
    рассматривает.
    """

    code = "actor_label_required"
    message = "Shared agent token requires the X-Actor-Label header"


class InvalidActorLabelError(ValidationError):
    """Метка временного агента не соответствует шаблону."""

    code = "invalid_actor_label"
    message = "Actor label is invalid"


# --- Токены доступа -------------------------------------------------------------


class TokenNotFoundError(NotFoundError):
    """Токена с таким идентификатором нет."""

    code = "token_not_found"
    message = "Token not found"


# --- Проекты --------------------------------------------------------------------


class ProjectNotFoundError(NotFoundError):
    """Проекта с таким ключом нет."""

    code = "project_not_found"
    message = "Project not found"


class ProjectKeyTakenError(ConflictError):
    """Ключ проекта уже занят: ключи уникальны без учёта регистра."""

    code = "project_key_taken"
    message = "Project key is already taken"


class InvalidProjectKeyError(ValidationError):
    """Ключ проекта не соответствует шаблону."""

    code = "invalid_project_key"
    message = "Project key is invalid"


class ProjectDescriptionTooLongError(ValidationError):
    """Описание проекта длиннее предела (`app/domain/projects.py`).

    Текст не обрезается: он либо помещается, либо остаётся у вызывающего целиком —
    длинное место ему в атрибутах и в деле проекта (TRK#84).
    """

    code = "project_description_too_long"
    message = "Project description is too long"


class ProjectNotAllowedError(PermissionDeniedError):
    """Проект закрыт этому агенту его режимом доступа (TRK~28#6).

    Из списков, поиска, ленты и входящей закрытый проект исчезает молча; по прямому
    адресу отказ называет проект: `details.project` — его ключ.
    """

    code = "project_not_allowed"
    message = "This project is closed to the agent; the owner opens it under Access"


class ProjectAccessModeInvalidError(ValidationError):
    """Режим доступа к проектам — не `all`, `except` и не `only`.

    `details.mode` — присланное значение, `details.allowed` — допустимые.
    """

    code = "project_access_mode_invalid"
    message = "Project access mode is invalid"


class ParticipantNotAgentError(ValidationError):
    """Доступ к проектам настраивается агенту; у человека ограничений нет.

    `details.name` — имя участника, `details.kind` — его род.
    """

    code = "participant_not_agent"
    message = "Project access is configured for agents only"


class ProjectArchivedError(ConflictError):
    """Проект в архиве: он и его задачи заморожены для изменений (TRK#101).

    Возникает в одном месте — `app/services/freeze.py`. Единственное изменение, которое
    архив пропускает, — снятие связи с его задачей (`unlink`); всё остальное ждёт
    восстановления проекта.
    """

    code = "project_archived"
    message = "Project is archived: it and its tasks are frozen"


class ProjectNotArchivedError(ConflictError):
    """Восстанавливать нечего: проект не в архиве."""

    code = "project_not_archived"
    message = "Project is not archived"


class ProjectReasonRequiredError(ValidationError):
    """Архивирование и восстановление проекта требуют непустой причины `reason`."""

    code = "project_reason_required"
    message = "Archiving or restoring a project requires a reason"


# --- Области ----------------------------------------------------------------------


class AreaNotFoundError(NotFoundError):
    """Области с таким адресом нет: проект есть, ключа в нём нет (TRK#57)."""

    code = "area_not_found"
    message = "Area not found"


class AreaKeyTakenError(ConflictError):
    """Ключ области уже занят в этом проекте: ключи уникальны без учёта регистра."""

    code = "area_key_taken"
    message = "Area key is already taken in this project"


class InvalidAreaKeyError(ValidationError):
    """Адрес новой области не `ПРОЕКТ/ключ` или ключ не по шаблону."""

    code = "invalid_area_key"
    message = "Area key is invalid"


class AreaDescriptionTooLongError(ValidationError):
    """Описание области длиннее предела (`app/domain/areas.py`); не обрезается."""

    code = "area_description_too_long"
    message = "Area description is too long"


class AreaArchivedError(ConflictError):
    """Область в архиве: карточка, атрибуты и дело заморожены (TRK#57).

    Возникает в одном месте — `app/services/freeze.py`, после проверки архива проекта:
    архив проекта называется первым.
    """

    code = "area_archived"
    message = "Area is archived: its card, attributes and case are frozen"


class AreaNotArchivedError(ConflictError):
    """Восстанавливать нечего: область не в архиве."""

    code = "area_not_archived"
    message = "Area is not archived"


class AreaProjectMismatchError(ValidationError):
    """Область другого проекта: задаче подходит область её собственного проекта.

    Оба проекта — в `details` (`task_project`, `area_project`), и по ним агент видит,
    чья область назвал (TRK#57).
    """

    code = "area_project_mismatch"
    message = "Area belongs to another project than the task"


class AreaRequiredError(ValidationError):
    """У новой задачи области нет, а она обязательна; снять область у задачи нельзя.

    Отказ создания, переноса в другой проект и правки `area: null`. Трекер область не
    ставит и не подбирает: в `details` — проект и адреса его неархивных областей
    (`areas`, список может быть пуст), выбор остаётся агенту. Старые задачи без области
    читаются и правятся по другим полям как раньше.
    """

    code = "area_required"
    message = "A task needs an area: name one of the project's areas"


class AreaReasonRequiredError(ValidationError):
    """Архивирование и восстановление области требуют непустой причины `reason`."""

    code = "area_reason_required"
    message = "Archiving or restoring an area requires a reason"


# --- Обсуждения -------------------------------------------------------------------


class DiscussionNotFoundError(NotFoundError):
    """Обсуждения с таким адресом нет: проект есть, номера в нём нет (решение `TRK#51`)."""

    code = "discussion_not_found"
    message = "Discussion not found"


class InvalidDiscussionAddressError(ValidationError):
    """Адрес обсуждения не разбирается как `ПРОЕКТ~номер`; форма — в `details.expected`."""

    code = "invalid_discussion_address"
    message = "Discussion address is invalid"


class DiscussionClosedError(ConflictError):
    """Обсуждение закрыто: любая запись, привязка, отвязка и повторное закрытие — отказ.

    Закрытое обсуждение заморожено и снова не открывается (`TRK#51`, пункты 1 и 7):
    уточнение — новое обсуждение со ссылкой на прежнее в `refs`. Возникает в одном месте —
    `app/services/freeze.py`, после проверки архива проекта.
    """

    code = "discussion_closed"
    message = "Discussion is closed: its case and its tasks are frozen"


class DiscussionHasOpenQuestionsError(ConflictError):
    """Закрытие обсуждения, в деле которого есть вопрос без ответа: адреса вопросов
    (`TRK~7#3`) — в `details.questions`.

    Конфликт состояния: то же закрытие пройдёт после `answer` на каждый вопрос — ответом
    по существу или снятием (`withdrawn`). Иначе привязанные задачи перестали бы ждать
    ответа, которого никто не дал (`TRK#51`, п. 7).
    """

    code = "discussion_has_open_questions"
    message = "Discussion has questions with no answer"


class DiscussionTaskExistsError(ConflictError):
    """Задача уже привязана к этому обсуждению: привязка хранится одной строкой.

    Конфликт состояния, а не ошибка формы, как `link_exists`: результат запроса уже
    достигнут.
    """

    code = "discussion_task_exists"
    message = "Task is already attached to the discussion"


class DiscussionTaskNotFoundError(NotFoundError):
    """Задача не привязана к этому обсуждению — отвязывать нечего.

    Отдельный код, а не `task_not_found`: и задача, и обсуждение есть, нет именно
    привязки, как у `link_not_found`.
    """

    code = "discussion_task_not_found"
    message = "Task is not attached to the discussion"


# --- Атрибуты проекта и области ---------------------------------------------------


class AttributeNotFoundError(NotFoundError):
    """Атрибута с таким именем (без учёта регистра) у проекта или области нет."""

    code = "attribute_not_found"
    message = "Attribute not found"


class InvalidAttributeNameError(ValidationError):
    """Имя атрибута не соответствует шаблону."""

    code = "invalid_attribute_name"
    message = "Attribute name is invalid"


class AttributeValueTooLongError(ValidationError):
    """Значение атрибута длиннее предела (`app/domain/attributes.py`)."""

    code = "attribute_value_too_long"
    message = "Attribute value is too long"


class AttributeReasonRequiredError(ValidationError):
    """Изменение и снятие атрибута требуют непустой причины `reason`.

    Заведение — нет: причина нужна там, где прежнее значение перестаёт быть верным, и
    преемник должен узнать почему (TRK#85).
    """

    code = "attribute_reason_required"
    message = "Changing or removing an attribute requires a reason"


# --- Задачи ---------------------------------------------------------------------------


class TaskNotFoundError(NotFoundError):
    """Задачи с таким ключом нет."""

    code = "task_not_found"
    message = "Task not found"


class InvalidTaskKeyError(ValidationError):
    """Ключ задачи не разбирается как `КЛЮЧ-НОМЕР`."""

    code = "invalid_task_key"
    message = "Task key is invalid"


class TaskFieldsInvalidError(ValidationError):
    """Одно или несколько полей задачи не проходят проверку; все замечания в `details.fields`.

    У `decisions` причины называют, почему ссылка — не решение проекта или области
    (TRK#108; TRK#57, раздел 5): `task_entry` (запись задачи `TRK-42#7`),
    `not_a_decision_ref` (не ссылка вида `TRK#15` или `TRK/mcp#3`), `unknown_project`,
    `unknown_area`, `unknown_entry` и `not_a_decision` (запись дела проекта или области
    другого типа).
    """

    code = "task_fields_invalid"
    message = "Task fields are invalid"


class TaskVersionConflictError(ConflictError):
    """Версия задачи разошлась: её изменили между чтением и записью.

    Отдельный код, а не общий `conflict`: клиент по нему понимает, что нужно перечитать
    задачу и повторить изменение, а не что запрос был неверным. Тихая перезапись здесь
    хуже отказа — потерянное чужое изменение обнаруживается спустя дни.
    """

    code = "version_conflict"
    message = "Task version is outdated"


class TaskClosedError(ConflictError):
    """Задача в `done` или `cancelled`: поля не меняются, и связи, влияющие на переходы, тоже.

    Влияющие виды — `parent`/`child` и `blocks`/`blocked_by`: они задним числом сделали бы
    неверным уже случившееся. `relates` этим кодом не отвечает никогда: он ничего не
    двигает, и именно им закрытую задачу связывают с её продолжением (TRK#143).
    """

    code = "task_closed"
    message = "Task is closed"


class TaskFieldLockedError(ConflictError):
    """Поле не редактируется в этом статусе: содержание задачи меняется только в `backlog`.

    Это конфликт состояния, а не ошибка формы запроса: тот же запрос пройдёт, когда
    задача вернётся в `backlog`.
    """

    code = "task_field_locked"
    message = "Field cannot be changed in the current status"


class TaskChecksFrozenError(ConflictError):
    """Проверки задачи, уже входившей в `in_progress`, не правятся.

    Проверка — условие, с которым задачу взяли в работу; невыполнимую закрывают исходом
    `unverifiable`, а не переписывают. Ключ задачи и номер записи первого входа — в
    `details`. Остальные поля правятся в `backlog`, как и прежде.
    """

    code = "task_checks_frozen"
    message = "Checks cannot be changed after the task has entered in_progress"


class TransitionNotAllowedError(ConflictError):
    """Перехода между этими статусами нет в таблице; допустимые перечислены в `details.allowed`."""

    code = "transition_not_allowed"
    message = "Transition is not allowed"


class TransitionReasonRequiredError(ValidationError):
    """Шаг назад по цепочке статусов и отмена требуют причины `reason`."""

    code = "transition_reason_required"
    message = "Transition requires a reason"


class ClosingNotATransitionError(ConflictError):
    """`done` достигается только сценарием закрытия, а не переводом статуса.

    Закрытие подшивает вердикты и сводку и переводит задачу одной транзакцией: у него
    свой вызов (`close_task` в MCP, `POST /tasks/{task_key}/close` в REST). Перевод
    статуса в `done` отдельным ходом отклоняется — двумя дверями в `done` были бы два
    поведения, из которых проверялось бы одно.

    Конфликт состояния, а не ошибка формы: сам ход существует, у него другая дверь.
    """

    code = "closing_not_a_transition"
    message = "Closing a task is a separate call, not a status transition"


class TaskSectionsIncompleteError(ValidationError):
    """Перед `open` четыре раздела должны быть заполнены, а `checks` — не пуст.

    Незаполненные разделы перечислены в `details.fields` все сразу.
    """

    code = "task_sections_incomplete"
    message = "Task sections are incomplete"


class TaskMoveReasonRequiredError(ValidationError):
    """Перенос задачи в другой проект требует непустой причины `reason` (TRK#113)."""

    code = "task_move_reason_required"
    message = "Moving a task to another project requires a reason"


class TaskMoveBatchSizeInvalidError(ValidationError):
    """Список ключей переноса пуст или длиннее потолка: границы и присланное — в `details`.

    Отказ целиком и до первого переноса (TRK-309): пустой список — не «ничего не
    перенесено успешно», а вызов без предмета; лишние ключи не отрезаются молча —
    хвост списка, оставшийся на месте, читался бы как перенесённый. По числам в
    подробностях звавший сразу режет список на пакеты.
    """

    code = "task_move_batch_size_invalid"
    message = "Number of tasks in one move is outside the allowed range"


class TaskAlreadyInProjectError(ConflictError):
    """Перенос в проект, где задача уже лежит: переносить некуда (TRK#114).

    Отказ, а не тихое «ничего не изменилось»: перенос — явное действие с причиной и
    записью `moved`, и вызов, не сделавший ни того, ни другого, не должен отвечать так,
    будто сделал. Чаще всего это повтор уже прошедшего переноса или опечатка в ключе
    проекта — вызывающий узнаёт это из `details`, где названы текущий ключ задачи и её
    проект. Конфликт состояния, а не ошибка формы: тот же запрос к задаче из другого
    проекта прошёл бы.
    """

    code = "task_already_in_project"
    message = "Task is already in this project"


# --- Дело ---------------------------------------------------------------------------


class EntryNotFoundError(NotFoundError):
    """Записи с таким номером в этой задаче нет."""

    code = "entry_not_found"
    message = "Case entry not found"


class EntryFieldsInvalidError(ValidationError):
    """Запись не проходит проверку формы; все замечания сразу — в `details.fields`.
    Снять (`withdrawn`) или заменить (`replaced`) можно только вопрос, на который ещё не
    ответили: у отвеченного это `already_answered`. Ответ с `choice`, которой нет среди
    вариантов вопроса, — `not_an_option`; у вопроса без вариантов — `question_has_no_options`.

    Один код на все замечания к записи — по той же причине, что и у полей задачи: агент
    исправляет запрос за одну попытку, читая список, а не за пять кругов «исправил
    одно — вылезло другое». Что именно не так, говорит `reason` каждого замечания:
    `required`, `not_allowed`, `service_type`, `out_of_range`, `unknown_participant`,
    `unknown_entry`, `not_a_question`; у вариантов вопроса — `not_a_list`, `not_an_object`,
    `empty_item`, `label_too_long`, `text_too_long`, `duplicate_label`;
    у ответа ещё `already_answered` (вопрос уже закрыт ответом), `not_an_option` и
    `question_has_no_options` (выбор варианта, см. выше) и
    `not_after_question` (заменивший вопрос задан не позже снимаемого);
    у записи через MCP — `too_long` (текст длиннее границы отказа: поле, длина `got`,
    граница `max`, видимый предел `limit`; до границы запись принимается с пометкой
    `over_limit`, `app/domain/write_limits.py`) и `too_many` (ссылок больше предела);
    у `refs` — `not_a_reference` (строка не ссылка трекера и не URL со схемой: `7`, `#7`,
    `docs/x.md`) и `malformed_entry_ref`; у `supersedes` решения и заметки проекта —
    `unknown_entry` и `not_a_decision` или `not_a_finding` (номер записи другого типа).
    """

    code = "entry_fields_invalid"
    message = "Case entry fields are invalid"


class QuestionNotATaskEntryError(ValidationError):
    """Вопрос в деле задачи: вопросы задают в обсуждениях (решение `TRK#51`, п. 6).

    Разговор с человеком живёт в обсуждении — узкая тема со своим итогом, к которой
    задача привязана, — и новый вопрос в деле задачи трекер не принимает ни из REST, ни из
    MCP. Прежние вопросы остаются в делах и читаются как есть, ответ на них (`answer`)
    по-прежнему подшивается. Отдельный код, а не `entry_fields_invalid` с `not_allowed`:
    клиенту, который задавал вопрос по задаче, нужна причина, а не список типов. Ключ
    задачи — в `details.key`.
    """

    code = "question_not_a_task_entry"
    message = "Questions are asked in discussions, not in a task's case"


class DecisionNotInForceError(ConflictError):
    """Решение проекта или области уже заменено другим, а его называют как действующее.

    Два места, один отказ (TRK#91, TRK#108; TRK#57, раздел 5): новое решение не
    заменяет уже заменённое — иначе у решения было бы два преемника, — и задача не ставит в
    `decisions` новую ссылку на заменённое — иначе отменённое обрастало бы ссылками. В
    `details.decisions` каждое такое решение и его преемник (`ref`, `superseded_by`).
    Конфликт состояния, а не ошибка формы: та же ссылка на преемника проходит.

    С проверкой человеком (TRK-755) отказ говорит и о решении, которое человек отклонил
    или удалил: преемника у него нет (`superseded_by: null`), а причина названа в
    `status` (`rejected` или `removed`). Так же отказывает и сама проверка решения,
    которое не действует, и номер, под которым решения в деле нет.
    """

    code = "decision_not_in_force"
    message = "Decision is not in force: it is superseded, rejected or removed"


class DecisionAlreadyConfirmedError(ConflictError):
    """Решение уже подтверждено человеком, а его подтверждают снова (TRK-755).

    Подтверждённым решение читается, если человек подтвердил его записью проверки или
    сам его подписал. Подтверждённое можно отклонить или удалить, а подтверждать ещё раз
    нечего. В `details` — адрес решения и номер записи подтверждения, если она есть.
    """

    code = "decision_already_confirmed"
    message = "Decision is already confirmed by a person"


class FindingNotInForceError(ConflictError):
    """Заметка дела проекта или области уже заменена другой, а её заменяют снова.

    Тот же отказ, что у решения (`DecisionNotInForceError`), для второй записи знания
    (решение TRK#48, раздел 2): у заметки не бывает двух преемников, и цепочка замен
    остаётся линейной. Код свой, а не общий с решением: код называет сущность, как
    `project_archived` и `area_archived` у одной механики архива. В
    `details.findings` каждая такая заметка и её преемник (`ref`, `superseded_by`).
    """

    code = "finding_not_in_force"
    message = "Finding is superseded by a later finding"


class SummaryRequiredError(ConflictError):
    """Выход из `in_progress` требует сводки, подшитой после последнего входа в него.

    Конфликт состояния, а не ошибка формы запроса: тот же переход пройдёт, как только
    сводка появится. Это единственная защита от вежливого ухода из работы без справки
    для преемника (TRK#188).
    """

    code = "summary_required"
    message = "Transition out of in_progress requires a summary"


class ChecksNotPassedError(ConflictError):
    """`in_progress → done` требует по каждой проверке вердикта не `failed`, подшитого
    после последнего входа в `in_progress`.

    Этот заход, а не всё дело: вердикты, подшитые раньше последнего входа в
    `in_progress`, остаются в деле, но не засчитываются, потому что относились к другой
    работе или к другой формулировке проверки.

    Незасчитанные проверки перечислены в `details.checks` парами `check_no` и `reason`:
    `no_verdict` — вердикта в этом заходе нет вовсе, `failed` — последний исход
    провальный. `partial` и `unverifiable` закрытию не мешают: с ними закрытие подшивает
    предупреждение. Что делать дальше, ошибка не говорит: это решение исполнителя, а не
    трекера.
    """

    code = "checks_not_passed"
    message = (
        "Some checks have no verdict, or a failed one, recorded since the last entry into "
        "in_progress"
    )


class WarningNotOpenError(ConflictError):
    """`acceptance` в задаче, где нечего принимать: открытого предупреждения нет.

    Предупреждение подшивает закрытие с проверками `partial` или `unverifiable`, и оно
    открыто, пока после него нет `acceptance` или `remark` (TRK#134). Принятие
    без него было бы записью, которая ничего не сняла, — а по ней читающий решил бы, что
    что-то было принято. В `details` — ключ задачи и номер последнего предупреждения с
    номером снявшей его записи, если предупреждение было.
    """

    code = "warning_not_open"
    message = "Task has no open warning to accept"


class AcceptanceByCloserError(ConflictError):
    """Предупреждение принимает та же подпись, что закрыла задачу.

    Предупреждение — это контроль над закрытием не целиком со стороны (решение
    TRK-561#11): исполнитель, снимающий своё предупреждение сам, этот контроль обнулил
    бы. Сравниваются подписи, без учёта сессий, — как у исполнителя на входе в
    `in_progress` (TRK#109). Вернуть задачу замечанием может любой. В `details`
    — ключ задачи, номер предупреждения и подпись.
    """

    code = "acceptance_by_closer"
    message = "The warning cannot be accepted by the signature that closed the task"


class ActorNotAddressableError(ValidationError):
    """Временный агент спрашивает свои вопросы, а адресовать его нельзя.

    Возникает только у выдачи вопросов «мне»: у токена без участника адресата нет, и
    пустой список молча соврал бы, что вопросов не пришло.
    """

    code = "actor_not_addressable"
    message = "A temporary agent cannot be an addressee; pass an explicit addressee"


class AddresseeWithAnyAddresseeError(ValidationError):
    """В выдаче вопросов назван адресат и тут же снято условие адресата.

    Отказ, а не выбор одного из двух: запрос противоречит сам себе, и любое молчаливое
    предпочтение отдало бы клиенту не тот список, о котором он думает.
    """

    code = "addressee_with_any_addressee"
    message = "Questions are filtered either by addressee or by any addressee, not by both"


# --- Связи ----------------------------------------------------------------------------


class InvalidLinkKindError(ValidationError):
    """Такого вида связи нет; допустимые перечислены в `details.allowed`."""

    code = "invalid_link_kind"
    message = "Link kind is invalid"


class LinkSelfError(ValidationError):
    """Связь задачи с самой собой запрещена — любого вида, включая `relates`."""

    code = "link_self_not_allowed"
    message = "A task cannot be linked to itself"


class LinkExistsError(ConflictError):
    """Такая связь между этими задачами уже есть.

    Конфликт состояния, а не ошибка формы: запрос правильный, просто его результат уже
    достигнут. Повтор ловится ещё и уникальным ограничением в базе — но только потому,
    что направление приведено к каноническому виду до вставки.
    """

    code = "link_exists"
    message = "Link already exists"


class LinkNotFoundError(NotFoundError):
    """Связи такого вида между этими задачами нет.

    Отдельный код, а не `task_not_found`: обе задачи существуют, нет именно связи, и
    клиенту это разные действия — перечитать карточку, а не проверять ключ.
    """

    code = "link_not_found"
    message = "Link not found"


class LinkReasonNotAllowedError(ValidationError):
    """Причину прислали связи задачи: она есть только у связи областей.

    Присланное не проглатывается (TRK/api#49): агент, поставивший причину задаче, решил бы,
    что она сохранена.
    """

    code = "link_reason_not_allowed"
    message = "Only an area link takes a reason"


class AreaLinkSelfError(ValidationError):
    """Связь области с самой собой запрещена (`app/domain/area_links.py`)."""

    code = "area_link_self_not_allowed"
    message = "An area cannot be linked to itself"


class AreaLinkExistsError(ConflictError):
    """Область-источник уже ссылается на эту область-цель.

    Направленная пара уникальна: `A → B` и `B → A` — две разные связи, повтором считается
    только та же пара в том же направлении. Ловится ещё и уникальным ограничением базы.
    """

    code = "area_link_exists"
    message = "Area link already exists"


class AreaLinkNotFoundError(NotFoundError):
    """Связи между этими областями в этом направлении нет.

    Отдельный код, а не `area_not_found`: обе области существуют, нет именно связи.
    """

    code = "area_link_not_found"
    message = "Area link not found"


class AreaLinkReasonRequiredError(ValidationError):
    """Причина связи областей пуста после обрезки пробелов."""

    code = "area_link_reason_required"
    message = "An area link requires a reason"


class AreaLinkReasonTooLongError(ValidationError):
    """Причина связи областей длиннее предела (`MAX_AREA_LINK_REASON_LENGTH`); не обрезается."""

    code = "area_link_reason_too_long"
    message = "The area link reason is too long"


class LinkCycleError(ConflictError):
    """Связь замкнула бы кольцо в иерархии или в блокировках.

    Проверяется по рёбрам **одного** вида: иерархия и блокировки — два независимых
    графа, и родитель, заблокированный своими детьми, кольцом не является
    (TRK#139). Обе стороны отказанной связи лежат в `details`.
    """

    code = "link_cycle_detected"
    message = "Link would create a cycle"


class TaskHasParentError(ConflictError):
    """У задачи уже есть родитель: второй не ставится, нынешний назван в `details.parent`.

    Родитель у задачи один, детей сколько угодно (слово владельца 2026-09-24, TRK-135).
    Отказ одинаков, с какой стороны ни просить: `parent` со стороны нового родителя и
    `child` со стороны ребёнка — одна и та же строка связи. Сменить родителя — снять
    нынешнюю связь и поставить новую.
    """

    code = "task_has_parent"
    message = "Task already has a parent"


class TaskBlockedError(ConflictError):
    """Вход в `in_progress` при незакрытом блокере: ключи блокеров в `details.blockers`.

    Конфликт состояния, а не ошибка формы запроса: тот же переход пройдёт, как только
    блокеры закроются. Закрытие блокера статус задачи не меняет: его дожидается
    назначатель, читающий ленту (TRK#172).
    """

    code = "task_blocked"
    message = "Task has an open blocker"


class TaskHasOpenBlockingQuestionsError(ConflictError):
    """Вход в `in_progress` при вопросе без ответа, который держит работу: адреса вопросов в
    `details.questions` — `TRK-42#3` у вопроса `blocking` в деле задачи, `TRK~7#3` у вопроса
    в незакрытом обсуждении, к которому задача привязана.

    Без статуса ожидания дверь в работу держит сам носитель (TRK#119; решение
    владельца `TRK-569#9`, развилка 3), как блокер держит её у `task_blocked`. Вопрос
    обсуждения держит всегда: признака `blocking` у него нет (решение `TRK#51`, п. 4).
    Конфликт состояния: тот же переход пройдёт после `answer` на каждый из названных
    вопросов — ответом по существу или снятием (`withdrawn`). Неблокирующий вопрос в деле
    задачи вход не держит.
    """

    code = "task_has_open_blocking_questions"
    message = "Task has open blocking questions"


class TaskDeferredError(ConflictError):
    """Вход в `in_progress` до момента `not_before` по часам базы: момент в `details.not_before`.

    Третий носитель ожидания (решение проекта `TRK#47`): поле держит только вход в работу.
    Конфликт состояния: тот же переход пройдёт, когда часы базы дойдут до момента или
    поле снимут (`not_before: null`). Наступление момента ничего не подшивает и статус не
    меняет.
    """

    code = "task_deferred"
    message = "Task is deferred until its not_before moment"


class AssigneeRequiredError(ConflictError):
    """Вход в `in_progress` у задачи без исполнителя.

    В работу задачу берёт её исполнитель (TRK#109), и задача без него
    не называет, кому поручена. Конфликт состояния, а не ошибка формы: тот же переход
    пройдёт, когда исполнитель будет назначен. Сам трекер его не назначает — это
    автоматика, а трекер журнал.
    """

    code = "assignee_required"
    message = "Task has no assignee"


class AssigneeMismatchError(ConflictError):
    """Вход в `in_progress` не от исполнителя задачи.

    Исполнитель и подпись того, кто переводит (имя участника токена или метка
    временного агента), лежат в `details.assignee` и `details.requester`: отказ говорит,
    кому задача поручена и кто просит. Сессии под одним именем правило не различает —
    сравниваются подписи (TRK#205).
    """

    code = "assignee_mismatch"
    message = "Task is assigned to someone else"


class TaskHasUnclosedChildrenError(ConflictError):
    """Закрытие задачи при детях не в `done` и не в `cancelled`.

    Закрытие — это и `done`, и `cancelled`: отменённый родитель оставил бы за собой
    работу, чья причина существовать только что исчезла.

    Незакрытые дети перечислены в `details.children`. Статусы по связям не
    распространяются: трекер не закрывает детей сам, он только не даёт закрыть родителя.
    """

    code = "task_has_unclosed_children"
    message = "Task has children that are not closed"


class TaskHasOpenDiscussionsError(ConflictError):
    """Закрытие или отмена задачи, пока привязанное к ней обсуждение не закрыто: адреса
    обсуждений — в `details.discussions`.

    Задача, привязанная к обсуждению, зависит от его итога (`TRK#51`, п. 4): закрыть её
    раньше значило бы забыть обсуждение, а закрыть его потом было бы некому. Конфликт
    состояния: тот же ход пройдёт, когда обсуждение закроют с итогом или задачу отвяжут.
    """

    code = "task_has_open_discussions"
    message = "Task has discussions that are not closed"


# --- Поиск ------------------------------------------------------------------------------


class InvalidSearchQueryError(ValidationError):
    """Строка на языке запросов не разбирается.

    В `details` — сама строка, позиция символа с нуля и причина отказа; там же, где
    выбор конечен, `expected` или `allowed`. Позиция обязательна: без неё агент
    исправляет запрос перебором, а не чтением ответа.
    """

    code = "invalid_search_query"
    message = "Search query cannot be parsed"


class SearchFieldUnknownError(ValidationError):
    """Имени поля отбора или ключа сортировки нет: допустимые перечислены в `details.allowed`.

    Не `404`: для поиска незнакомое имя — неверный фильтр, а не отсутствующий ресурс, и
    `404` на списке задач сбивал бы клиента с толку.
    """

    code = "search_field_unknown"
    message = "Search field is unknown"


class SearchOperatorNotSupportedError(ValidationError):
    """Оператор к этому полю неприменим: допустимые перечислены в `details.allowed`.

    Отдельный код от «неверного значения»: клиент чинит эти два случая по-разному —
    здесь он меняет форму условия, а не то, что в нём написано.
    """

    code = "search_operator_not_supported"
    message = "Operator is not supported for this field"


class SearchValueInvalidError(ValidationError):
    """Значение условия не разрешается: нет такого проекта, статуса, не число.

    В `details` — имя поля, позиция значения в исходной строке и причина; у полей с
    конечным набором значений там же `allowed`.
    """

    code = "search_value_invalid"
    message = "Search value is invalid"


# --- Лента журнала ------------------------------------------------------------------


class JournalWaitTooLongError(ValidationError):
    """Запрошенное ожидание больше потолка: потолок и запрошенное лежат в `details`.

    Не срезание до потолка молча: ждущий, попросивший десять минут и получивший минуту,
    решил бы по пустому ответу, что за десять минут ничего не случилось. Отказ с числом
    в подробностях позволяет ему сразу построить свой цикл из нескольких ожиданий.
    """

    code = "journal_wait_too_long"
    message = "Requested wait exceeds the ceiling"


class JournalTooManyTasksError(ValidationError):
    """Задач в одном фильтре ленты больше потолка: потолок и присланное — в `details`.

    Не усечение списка молча: ждущий, назвавший шестьдесят дел и получивший записи по
    пятидесяти, прочитал бы тишину по остальным как «там ничего не происходит» — то
    есть как ответ. С числом в подробностях он строит свой цикл из нескольких ожиданий.
    """

    code = "journal_too_many_tasks"
    message = "Too many tasks in one journal filter"


class InvalidJournalCursorError(ValidationError):
    """`Last-Event-ID` потока не разбирается как сквозной номер записи.

    Молчаливый старт «с текущего момента» был бы хуже отказа: клиент считал бы себя
    догнавшим, не будучи им, и разошёлся бы с сервером незаметно. Несуществующий номер
    при этом законен — записи постоянны, и продолжить можно с любого номера.
    """

    code = "invalid_journal_cursor"
    message = "Last-Event-ID is not a journal sequence number"


class JournalStreamLimitError(TooManyRequestsError):
    """Открытых потоков журнала на этом процессе столько, сколько разрешено настройкой.

    В `details` — сколько открыто и сколько можно. Отказ приходит **до** первого кадра:
    после `200` сказать «нельзя» уже нечем, и клиент увидел бы обрыв без объяснения.
    """

    code = "journal_stream_limit"
    message = "Too many open journal streams"


# --- Идемпотентность ------------------------------------------------------------------


class InvalidIdempotencyKeyError(ValidationError):
    """Ключ идемпотентности пуст или длиннее допустимого.

    Отказ, а не молчаливый пропуск ключа: клиент, чей ключ выбросили, считает вызов
    защищённым от повтора, не будучи защищённым, — и узнаёт об этом вторым объектом.
    """

    code = "invalid_idempotency_key"
    message = "Idempotency key is invalid"


class IdempotencyKeyReusedError(ConflictError):
    """Ключ идемпотентности уже использован другим запросом.

    Ключ обещает «это тот же самый вызов», и обещание проверяется отпечатком: тот же
    ключ с другим телом или на другой операции означает, что клиент переиспользовал
    ключ. В `details` — операция, за которой ключ закреплён, и срок его жизни: этого
    хватает, чтобы понять, повторять с новым ключом или чинить генератор ключей.
    """

    code = "idempotency_key_reused"
    message = "Idempotency key was used for a different request"


# --- Учётные записи и вход -----------------------------------------------------------


class AccountNotFoundError(NotFoundError):
    """Учётной записи с таким идентификатором или почтой нет."""

    code = "account_not_found"
    message = "Account not found"


class AccountEmailTakenError(ConflictError):
    """Почта уже занята другой учётной записью: адреса уникальны без учёта регистра."""

    code = "account_email_taken"
    message = "Account email is already taken"


class InvalidEmailError(ValidationError):
    """Почта не похожа на адрес: нет `@`, пустая часть, пробел или слишком длинная."""

    code = "invalid_email"
    message = "Email is invalid"


class WeakPasswordError(ValidationError):
    """Новый пароль не годится: короче минимума или длиннее потолка.

    `details.reason` называет правило (`too_short`, `too_long`), а `details.min_length` и
    `details.max_length` — границы. Самого пароля в ответе нет никогда.
    """

    code = "weak_password"
    message = "Password does not meet the rules"


class ParticipantHasAccountError(ConflictError):
    """У этого участника учётная запись уже есть: у человека она одна."""

    code = "participant_has_account"
    message = "Participant already has an account"


class AccountRequiresHumanError(ValidationError):
    """Учётную запись заводят только человеку: агенты ходят токенами, входить им некуда."""

    code = "account_requires_human"
    message = "Only a human participant can have an account"


class AdminRequiredError(PermissionDeniedError):
    """Управление людьми открыто только администратору (TRK#192).

    Отдельный код, а не общий `permission_denied`: клиенту это другое решение — не
    перевыпускать токен, а спросить администратора. `details.action` называет действие.
    """

    code = "admin_required"
    message = "Only an administrator can manage accounts"


class ForeignAgentError(PermissionDeniedError):
    """Ключ агента с чужим хозяином выпускает только администратор (TRK-475#14).

    Отдельный код, а не общий `permission_denied`: клиенту это другое решение — выпустить
    ключ своему агенту или попросить администратора. `details` называет агента и хозяина.
    """

    code = "agent_owned_by_another"
    message = "Only an administrator can issue a token to an agent owned by another person"


class HumanTokenNotAllowedError(PermissionDeniedError):
    """Ключ человеку не выпускается: человек входит в интерфейс, а не ходит с токеном (TRK-469#25).

    Отказ для всех выпускающих, администратора и сам трекер включены: ключ говорил бы от
    имени человека, а человеку токены не нужны, его доступ — вход в интерфейс. Ключ
    нужен агенту: выпустить его надо участнику-агенту или без участника (общий).
    """

    code = "human_token_not_allowed"
    message = "A key cannot be issued to a person: people sign in, keys are for agents"


class LastAdminError(ConflictError):
    """Действие оставило бы установку без действующего администратора.

    Отключить или лишить флага последнего действующего администратора нельзя: заводить
    людей и сбрасывать им пароли стало бы некому, кроме команды на сервере.
    """

    code = "last_admin"
    message = "The installation must keep at least one active administrator"


class CurrentPasswordMismatchError(ValidationError):
    """Смена своего пароля прислала неверный прежний пароль.

    Не `401`: токен запроса действует, неверно поле тела, и клиент не должен принимать
    это за конец сеанса.
    """

    code = "current_password_mismatch"
    message = "Current password does not match"


class PasswordAttemptsExceededError(TooManyRequestsError):
    """Неудачных попыток входа за окно столько, сколько разрешено: пароль не проверяется.

    Окон три: на адрес клиента, на почту и общий потолок установки, выше обоих
    (TRK#198). Какое отказало, говорит `details.scope` — `address`,
    `account` или `installation`; там же `limit` этого окна, `window_seconds` и
    `retry_after` (через сколько секунд освободится место). То же число секунд несёт
    заголовок `Retry-After`.
    """

    code = "password_attempts_exceeded"
    message = "Too many password attempts"

    def response_headers(self) -> dict[str, str]:
        return {"Retry-After": str(self.details["retry_after"])}


# --- Перенос установки (TRK-100) ----------------------------------------------------


class ArchiveFormatUnsupportedError(ValidationError):
    """Документ — не архив установки этой раскладки: чужой `format` или `format_version`.

    `details` называет присланные значения и те, что приёмник понимает (`supported`).
    """

    code = "archive_format_unsupported"
    message = "This is not an installation archive this Casefile can read"


class ArchiveInvalidError(ValidationError):
    """Архив противоречит сам себе или схеме своей ревизии.

    `details.reason` называет, что не так: `duplicate_table`, `excluded_table`,
    `bad_columns`, `row_width` — форма документа; `unknown_table`, `missing_table`,
    `column_mismatch` — таблицы и колонки не те, что у схемы на ревизии архива;
    `rejected_row` — Postgres не принял значение (`details.error` — его сообщение).
    Там же `table`, а где уместно — `row`, `expected` и `actual`.
    """

    code = "archive_invalid"
    message = "The installation archive is malformed"


class ArchiveRevisionUnknownError(ConflictError):
    """Ревизии схемы архива приёмник не знает: архив снят более новым Casefile.

    Переноса на более старую версию нет — миграции назад не идут (TRK-91#8). Выход —
    обновить приёмник и повторить приём. `details.schema_revision` — ревизия архива,
    `details.head` — последняя, которую знает приёмник.
    """

    code = "archive_revision_unknown"
    message = "The archive comes from a newer Casefile; update this installation first"


class InstallationNotEmptyError(ConflictError):
    """Приём архива в установку, где уже есть проекты.

    Архив заменяет данные приёмника целиком, а слияния двух трекеров нет: принять его
    может только пустая установка — свежая, где никто ещё не завёл ни одного проекта.
    `details.projects` — сколько их на приёмнике.
    """

    code = "installation_not_empty"
    message = "Only an installation without projects can take an archive"


# --- Файлы (TRK-734) ----------------------------------------------------------------


class TrackerFileNotFoundError(NotFoundError):
    """Файла с таким идентификатором в установке нет.

    Название не `FileNotFoundError`: так зовётся исключение самого Python.
    """

    code = "file_not_found"
    message = "File not found"


class FileFieldsInvalidError(ValidationError):
    """Имя или тип файла не проходят проверку; замечания — в `details.fields`.

    Причины: `required`, `too_long`, `not_text`, `bad_characters` (имя с управляющими
    символами или разделителем пути), `not_a_mime_type`. Список файлов записи проверяет
    запись: его замечания приходят кодом `entry_fields_invalid`, поле `files` (причины
    `not_a_list`, `too_many` с пределом в `max`, `not_an_id`, `duplicate`).
    """

    code = "file_fields_invalid"
    message = "File name or type is invalid"


class FileTooLargeError(ValidationError):
    """Файл больше предела установки `TRACKER_FILE_MAX_BYTES`.

    `details.size` — присланный размер, `details.max_bytes` — предел. Файл не
    сохраняется и не обрезается.
    """

    code = "file_too_large"
    message = "File is larger than this installation allows"


class FileDeletedError(ConflictError):
    """Файл удалён: от него осталось надгробие, байтов нет.

    Заменить такой файл, выдать его байты или приложить к новой записи нельзя; чтение
    карточки работает и показывает, кто и когда его удалил.
    """

    code = "file_deleted"
    message = "File was deleted: only its tombstone remains"


class TooManyFileLinksError(ConflictError):
    """Живых одноразовых ссылок на файлы слишком много; ждать срока жизни прежних."""

    code = "too_many_file_links"
    message = "Too many unused file links are open; wait for them to expire"


class FileLinkNotFoundError(NotFoundError):
    """Такой одноразовой ссылки на файл не выдавали."""

    code = "file_link_not_found"
    message = "No such file link"


class FileLinkUsedError(AppError):
    """Ссылка уже использована: она одноразовая."""

    code = "file_link_used"
    status_code = 410
    message = "This file link was already used; take a new one"


class FileLinkExpiredError(AppError):
    """Ссылка просрочена."""

    code = "file_link_expired"
    status_code = 410
    message = "This file link has expired; take a new one"


class FileLinkWrongKindError(AppError):
    """Ссылка открывает другое действие: скачивание не принимает загрузку и наоборот."""

    code = "file_link_wrong_kind"
    status_code = 405
    message = "This file link opens another action"


class FileCountMismatchError(ConflictError):
    """Число файлов под отбор не совпало с тем, что подтвердил человек: ничего не удалено.

    Удаление по отбору и «всех» называет число, которое человек увидел и подтвердил;
    пока отбор менялся (кто-то загрузил или удалил файл), число могло разойтись.
    `details.expected` — подтверждённое число, `details.actual` — сколько файлов подходит
    сейчас.
    """

    code = "file_count_mismatch"
    message = "The number of matching files differs from the confirmed one; nothing was deleted"


# --- Настройки установки (TRK-743) --------------------------------------------------


class InstallationSettingNotFoundError(NotFoundError):
    """Настройки с таким именем в реестре нет.

    Реестр — ровно семь параметров установки, годных человеку
    (`app/domain/installation_settings.py`); `details.name` — присланное имя.
    """

    code = "installation_setting_not_found"
    message = "Installation setting not found"


class InstallationSettingInvalidError(ValidationError):
    """Значение настройки не проходит правила реестра: тип или пределы.

    `details.name` — настройка, `details.reason` — `not_an_integer`, `not_a_boolean`,
    `not_a_duration`, `too_small` или `too_large`; для пределов в `details.minimum` и
    `details.maximum` (числа в единицах настройки, срок — в секундах). В таблицу ничего
    не попадает.
    """

    code = "installation_setting_invalid"
    message = "Installation setting value is invalid"


# --- Скилы ----------------------------------------------------------------------


class SkillNotFoundError(NotFoundError):
    """Скила с таким именем в каталоге `skills/` нет; в подробностях — имена каталога."""

    code = "skill_not_found"
    message = "Skill not found"
