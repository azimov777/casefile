"""Конфигурация приложения: читается из переменных окружения и валидируется Pydantic."""

import ipaddress
import re
from datetime import timedelta
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, HttpUrl, PostgresDsn, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

#: Имя хоста по RFC 1123: метки из букв, цифр и дефиса через точку. Имя службы compose
#: (`ui`) — частный случай.
_HOST_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
HOST_NAME = re.compile(rf"{_HOST_LABEL}(?:\.{_HOST_LABEL})*")


class Settings(BaseSettings):
    """Настройки приложения.

    Источники по возрастанию приоритета: значения по умолчанию и переменные окружения.
    Все переменные окружения — с префиксом `TRACKER_`.

    Файл `.env` приложение не ищет само, хотя pydantic-settings это умеет: его
    доставляет контейнеру Compose (`env_file:` в обоих контурах), и источник у настроек
    остаётся один. Пока файл читали ещё и отсюда, работало это только в дев-контуре —
    там репозиторий смонтирован томом и файл случайно оказывался как `/app/.env`, —
    а в прод-образе `.env` нет вовсе (`.dockerignore`), и правка файла на проде не
    меняла ничего (`TRK/docker#25`).
    """

    model_config = SettingsConfigDict(
        env_prefix="TRACKER_",
        extra="ignore",
    )

    environment: Literal["local", "test", "production"] = "local"
    debug: bool = False

    # Адреса и порта HTTP-сервера здесь нет: uvicorn запускается командой сервиса Compose
    # (`--host 0.0.0.0 --port 8000`), а наружу порт публикуется переменной `TRACKER_PORT`
    # в самом `docker-compose.yml`. Поле в настройках было бы третьим местом, где написан
    # порт, и первым, которое разойдётся с остальными. У MCP-сервера иначе: там процесс
    # поднимает сервер сам и адрес с портом читает отсюда.

    database_url: PostgresDsn = Field(
        default="postgresql+asyncpg://tracker:tracker@localhost:5432/tracker",
        description="Main database URL; the driver must be asynchronous (asyncpg)",
    )
    test_database_url: PostgresDsn | None = Field(
        default=None,
        description="Test database URL; defaults to the main one with the `_test` suffix",
    )
    database_echo: bool = False
    database_pool_size: int = 5
    database_max_overflow: int = 10

    # --- Лента журнала ----------------------------------------------------------------
    # Потолок самого ожидания живёт не здесь, а в домене (`app/domain/journal.py`,
    # `MAX_WAIT_SECONDS`): он часть контракта — уезжает в схему параметра и в `details`
    # отказа, — а не настройка установки. Здесь только то, что владелец вправе крутить
    # под своё железо и своих клиентов.
    journal_wait_poll_interval: float = Field(
        default=5.0,
        gt=0,
        description=(
            "Seconds between the fallback journal checks made while waiting; waits are "
            "woken by PostgreSQL notifications and this is only the safety net for a "
            "listener whose connection died"
        ),
    )
    journal_stream_heartbeat_interval: float = Field(
        default=15.0,
        gt=0,
        description=(
            "Seconds between heartbeat comments in a journal stream. They keep proxies "
            "from closing an idle stream and let the server notice a client that went away"
        ),
    )
    journal_stream_max_connections: int = Field(
        default=50,
        ge=1,
        description=(
            "Open journal streams one process serves at once. Each takes a database "
            "connection while it reads the tail, so the pool bounds this from above"
        ),
    )

    # --- MCP-сервер для агентов ------------------------------------------------------
    # Отдельный процесс и отдельный порт: инструменты агента живут не в том же сервисе,
    # что REST фронтенда, и клиент MCP подключается прямо к нему.
    mcp_host: str = Field(
        default="0.0.0.0",
        description="Address the MCP server binds to; the container needs 0.0.0.0",
    )
    mcp_port: int = Field(default=8100, description="Port of the MCP server")
    mcp_path: str = Field(
        default="/mcp",
        description="Path of the streamable HTTP endpoint the MCP client connects to",
    )
    # Три поля выше — привязка процесса: где MCP слушает внутри контейнера. Это поле —
    # адрес снаружи, по которому к нему подключается клиент; из него интерфейс собирает
    # конфигурацию агента (`GET /api/v1/installation`). Совпадают они только у локальной
    # установки, поэтому умолчание выводится из привязки (`effective_mcp_public_url`), а
    # за прокси, на другой машине или с TLS владелец задаёт адрес целиком. По заголовкам
    # запроса адрес не угадывается намеренно: запрос пришёл на адрес интерфейса, а не
    # MCP, и заголовки пишет клиент (TRK#178; решение TRK-65#9).
    mcp_public_url: HttpUrl | None = Field(
        default=None,
        description=(
            "Address MCP clients connect to from outside, reported to the interface by "
            "`GET /api/v1/installation`. Unset or empty means the local default "
            "`http://localhost:<mcp_port><mcp_path>`; set it when clients reach MCP by "
            "another scheme, host, port or path: a proxy, TLS, another machine"
        ),
    )
    mcp_page_size: int = Field(
        default=25,
        ge=1,
        description=(
            "Default page size of the MCP listings that return one. Smaller than the "
            "REST default on purpose: a page of the human interface is scrolled, a page "
            "of a tool call is read into the agent context and paid for in tokens"
        ),
    )
    mcp_text_limit: int = Field(
        default=2000,
        ge=200,
        description=(
            "Characters of a long text (the task description, one of its five sections) "
            "that `search_tasks` returns before clipping it. The clip is always reported "
            "next to the value, and the whole task is one `get_task` away. It does not "
            "apply to entry bodies: the pages of case entries cut a long body at the "
            "entry write limit, and its rest is read by `body_from`"
        ),
    )

    # --- Файлы ------------------------------------------------------------------------
    file_max_bytes: int = Field(
        default=25 * 1024 * 1024,
        ge=1,
        description=(
            "Largest size in bytes of one stored file. A larger upload or replacement is "
            "refused with `file_too_large` and the limit in `details`. The bytes live in "
            "the database and travel inside the installation archive, so the limit also "
            "bounds the memory one upload and one archive row take"
        ),
    )

    file_unopened_days: int = Field(
        default=90,
        ge=1,
        description=(
            "`TRACKER_FILE_UNOPENED_DAYS`: days without opening after which an image "
            "(PNG, JPEG, GIF, WebP) gets the "
            "`unopened` mark and falls into the `unopened` filter of the file list. The "
            "tracker only computes the mark when it reads: it deletes nothing by itself, "
            "a person or an agent deletes the picked files. A document never gets the mark"
        ),
    )

    # Токен транспорта stdio (`python -m app.mcp --stdio`). У сообщения stdio нет HTTP-запроса,
    # а значит, и заголовка `Authorization`: процесс представляется одним токеном на всё время
    # жизни. В HTTP не читается вовсе — там токен приходит с каждым запросом. `SecretStr` — по
    # той же причине, что у `password_hash` ниже.
    mcp_token: SecretStr | None = Field(
        default=None,
        description=(
            "API token the MCP server presents on every call when it runs over stdio "
            "(`python -m app.mcp --stdio`): a stdio message has no HTTP headers to carry "
            "one. Required in that mode, ignored over HTTP"
        ),
    )
    # Режим входа установки и адрес публикации портов (TRK-450). Оба пишет контур
    # (`docker-compose.prod.yml` — из `CASEFILE_LOGIN` и `CASEFILE_BIND`, той же
    # подстановкой, что у службы `ui`): процесс в контейнере не видит, куда опубликован
    # его порт, и без них служба mcp не знала бы, своя ли это машина. От них зависит,
    # кому `/authorize` выдаёт подключение: локально — сразу и только на петле, в сети —
    # после страницы входа (`app/services/oauth.py`, `app/mcp/consent.py`).
    login: Literal["local", "password"] = Field(
        default="local",
        description=(
            "Sign-in mode of the installation: `local` (empty value too) means this machine "
            "only, where the person is the owner and types nothing; `password` means people "
            "sign in with email and password. It decides how OAuth sign-in of an agent is "
            "consented: at once in `local`, on a sign-in page in `password`"
        ),
    )
    bind: str = Field(
        default="127.0.0.1",
        description=(
            "Address the installation publishes its ports on, as compose sets it "
            "(`CASEFILE_BIND`): the container cannot see it. OAuth sign-in without a page "
            "is granted only while it is a loopback address"
        ),
    )
    # Срок токена подключения OAuth (решение `TRK-469#24`). Конечный, чтобы `/token` отдал
    # `expires_in`: без него Codex считает токен вечным и не обновляет заранее. 30 дней, а
    # не час: час сегодня рвёт долгие сессии Codex (#32590). Отзыв в «Доступах» действует
    # сразу — токен непрозрачный, и долгий срок не открывает окна после отзыва.
    oauth_access_ttl: timedelta = Field(
        default=timedelta(days=30),
        gt=timedelta(0),
        description=(
            "Lifetime of an access token issued by OAuth sign-in, answered as `expires_in`: "
            "an ISO 8601 duration such as `P30D` or `PT1H`. The client renews it with its "
            "refresh token, which lives until the connection is revoked"
        ),
    )

    # Загрузка документов метаданных клиентов OAuth (TRK-477). `client_id` в `/authorize`
    # пишет любой, кто достучался до службы, а каждый новый адрес — поход в сеть до пяти
    # секунд. Предел и отрицательный кэш не дают потоку запросов гонять службу по сети.
    oauth_document_fetch_limit: int = Field(
        default=30,
        gt=0,
        description=(
            "How many client metadata documents the service downloads per minute, all "
            "clients together. A request past the limit is refused as an unknown client "
            "without touching the network; clients with a cached document are not affected"
        ),
    )
    oauth_document_refusal_ttl: timedelta = Field(
        default=timedelta(minutes=1),
        ge=timedelta(0),
        description=(
            "How long an address whose client metadata document failed to load or to pass "
            "the rules is not tried again: an ISO 8601 duration such as `PT1M`"
        ),
    )

    # --- Вход по почте и паролю -----------------------------------------------------
    # Учётные записи живут в базе (TRK#190). Здесь — только прежний пароль
    # установки, который переносится в учётную запись администратора, и срок сеанса.
    # `SecretStr` — чтобы значение не попало ни в `repr` настроек, ни в журнал. Разбирает
    # строку команда `local-token` (`app/cli.py`): испорченный хеш роняет подъём, а не
    # тихо оставляет администратора без пароля.
    password_hash: SecretStr | None = Field(
        default=None,
        description=(
            "Password hash of an installation locked by the owner password before accounts "
            "existed. It is no lock any more: `local-token` puts it as the password of the "
            "administrator account `owner@localhost` when that account has none, so the old "
            "password keeps signing in. Unset or empty, nothing is carried over"
        ),
    )
    session_hours: int = Field(
        default=168,
        ge=1,
        description=(
            "Lifetime of a browser session, in hours, counted from the sign-in. A session is "
            "a token with this deadline: it survives restarts of the API"
        ),
    )
    # Кому API верит адрес клиента в `X-Real-IP` (`app/api/client_address.py`). Адрес
    # нужен окну попыток входа: неудачи считаются на адрес, и написать его себе сам
    # клиент не должен. Верят не заголовку, а собеседнику: прод-контур называет здесь
    # службу `ui` — nginx своей установки, который перезаписывает заголовок адресом,
    # видимым ему самому. Пусто — адрес клиента это собеседник TCP, заголовков нет.
    real_ip_from: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description=(
            "Peers whose `X-Real-IP` header the API takes as the client address of a "
            "password login: IP addresses, networks or host names, comma-separated. A host "
            "name is resolved when a login arrives. Empty means the client is the TCP peer "
            "and no header is believed"
        ),
    )

    # --- Проверка нового выпуска ------------------------------------------------------
    # Единственный поход API во внешний мир: последний выпуск Casefile на GitHub, чтобы
    # интерфейс сказал человеку, что установка отстаёт (`app/services/releases.py`,
    # TRK-416). Идёт только в `production` — у дев-контура версия не из тега выпуска.
    release_check: bool = Field(
        default=True,
        description=(
            "Whether the API asks GitHub for the latest Casefile release, at most once an "
            "hour, so the interface can tell that a newer one is out "
            "(`GET /api/v1/installation/release`). Only a `production` installation asks; "
            "`false` means it never does"
        ),
    )

    # NoDecode отключает разбор значения как JSON: без него pydantic-settings падает
    # на строке «a,b» ещё до валидатора, потому что ждёт от списка JSON-массив.
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://localhost:5173"],
        description="Origins allowed for the browser frontend",
    )

    @field_validator("cors_origins", "real_ip_from", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """Список через запятую: `TRACKER_CORS_ORIGINS=a,b`, `TRACKER_REAL_IP_FROM=ui`.

        Пустая строка — пустой список: compose передаёт переменную всегда.
        """
        if isinstance(value, str) and not value.startswith("["):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("real_ip_from")
    @classmethod
    def _real_ip_from_names_peers(cls, value: list[str]) -> list[str]:
        """Каждая запись — адрес, сеть или имя хоста; опечатка роняет старт.

        Молча пропущенная запись значила бы, что nginx установки не назван доверенным, и
        окно попыток снова стало бы одним на всех клиентов — без единого признака почему.
        """
        for entry in value:
            try:
                ipaddress.ip_network(entry, strict=False)
            except ValueError:
                if not HOST_NAME.fullmatch(entry):
                    raise ValueError(
                        f"{entry!r} is not an IP address, a network or a host name"
                    ) from None
        return value

    @field_validator("login", mode="before")
    @classmethod
    def _empty_login_is_local(cls, value: object) -> object:
        """Пустое значение — своя машина: compose передаёт `${CASEFILE_LOGIN:-}` всегда."""
        if isinstance(value, str) and not value.strip():
            return "local"
        return value

    @property
    def bind_is_loopback(self) -> bool:
        """Опубликованы ли порты только на петле: `127.0.0.1`, `::1`, `localhost`."""
        host = self.bind.strip().strip("[]")
        if host.lower() == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    @field_validator("mcp_public_url", mode="before")
    @classmethod
    def _unset_public_url(cls, value: object) -> object:
        """Пустая строка значит «не задано», а не «неверный адрес».

        Compose передаёт переменную всегда — подстановкой `${TRACKER_MCP_PUBLIC_URL:-}` в
        `x-app-environment`, — и у установки, где её никто не задавал, она приезжает
        пустой. Без этого шага такой контур не поднялся бы вовсе: пустая строка не URL.
        Общий `env_ignore_empty=True` вместо него не годится: он поменял бы смысл пустого
        значения у соседей — `TRACKER_CORS_ORIGINS=` значит пустой список, а не умолчание.
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("mcp_public_url")
    @classmethod
    def _public_url_without_credentials(cls, value: HttpUrl | None) -> HttpUrl | None:
        """Адрес с `user:password@` отклоняется: он уезжает каждому держателю ключа.

        Интерфейс показывает адрес любым ключом, даже набора `task`, и вкладывает его в
        каждый фрагмент конфигурации клиента. Пароль в адресе стал бы общим для всех,
        кто видит интерфейс; авторизация MCP идёт заголовком, а не адресом.
        """
        if value is not None and (value.username or value.password):
            raise ValueError("must not carry credentials: every token holder sees this address")
        return value

    @field_validator("password_hash", mode="before")
    @classmethod
    def _unset_password_hash(cls, value: object) -> object:
        """Пустая строка — «переносить нечего»: compose передаёт переменную всегда, пустой у
        установки без прежнего пароля (`${TRACKER_PASSWORD_HASH:-}` в `x-app-environment`)."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def effective_mcp_public_url(self) -> str:
        """Адрес MCP для клиента снаружи: заданный целиком или локальный по привязке.

        Умолчание — `localhost` на порту и пути самого процесса: оба контура публикуют
        MCP на тот же порт хоста (`TRACKER_MCP_PORT` стоит по обе стороны проброса), так
        что для клиента на этой же машине адрес верен. Сдвинули порт — сдвинулся и адрес.
        """
        if self.mcp_public_url is not None:
            return str(self.mcp_public_url)
        return f"http://localhost:{self.mcp_port}{self.mcp_path}"

    @property
    def effective_test_database_url(self) -> str:
        """Адрес тестовой БД. По умолчанию — основная база с суффиксом `_test`."""
        if self.test_database_url is not None:
            return str(self.test_database_url)
        url = str(self.database_url)
        base, _, database = url.rpartition("/")
        return f"{base}/{database}_test"


@lru_cache
def get_settings() -> Settings:
    """Настройки приложения, единый экземпляр на процесс."""
    return Settings()
