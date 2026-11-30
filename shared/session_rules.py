from __future__ import annotations

from typing import Any

INTERACTIVE_APP_IDS = frozenset({"1cv8", "1cv8c", "webclient", "mobileclient"})
DEFAULT_ADMIN_USERS = frozenset({"admin", "administrator", "администратор"})
APPLICATION_NAMES = {
    "1cv8c": "1С:Предприятие (тонкий клиент)",
    "1cv8": "1С:Предприятие (толстый клиент)",
    "webclient": "Веб-клиент",
    "mobileclient": "Мобильный клиент",
    "designer": "Конфигуратор",
    "backgroundjob": "Фоновое задание",
    "comconnection": "COM-соединение",
    "webservice": "Веб-сервис",
    "httpservice": "HTTP-сервис",
}


def normalized(value: object) -> str:
    return "".join(character for character in str(value).casefold() if character.isalnum())


def application_name(value: object) -> str:
    raw = str(value).strip()
    return APPLICATION_NAMES.get(normalized(raw), raw or "Не указан")


def is_user_session(
    session: dict[str, Any], *, cluster_admin: str = "", excluded_users: tuple[str, ...] = ()
) -> bool:
    if not str(session.get("id", "")).strip():
        return False
    if normalized(session.get("app_id", "")) not in INTERACTIVE_APP_IDS:
        return False
    user = str(session.get("user_name", "")).strip().casefold()
    excluded = set(DEFAULT_ADMIN_USERS)
    excluded.update(value.strip().casefold() for value in excluded_users if value.strip())
    if cluster_admin.strip():
        excluded.add(cluster_admin.strip().casefold())
    return bool(user) and user not in excluded
