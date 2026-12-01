from __future__ import annotations

import ipaddress
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from shared import PROTOCOL_VERSION


class NodeApiError(RuntimeError):
    pass


class NodeAuthorizationError(NodeApiError):
    """Control Center rejected the saved long-lived Server Node credential."""


class NodeRegistrationConflict(NodeApiError):
    """Control Center refused registration (HTTP 409): code used or node exists."""


INSECURE_HTTP_ENV = "SESSION_CONTROL_ALLOW_INSECURE_HTTP"


def _is_loopback_host(host: str) -> bool:
    if host.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def validate_center_url(url: str) -> str:
    """Return a normalized Control Center URL or raise ValueError.

    Node tokens travel in the Authorization header, so plain HTTP is allowed
    only to a loopback center (or with an explicit lab override variable).
    """
    value = url.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Адрес Control Center должен начинаться с https:// и содержать имя сервера")
    if (
        parsed.scheme == "http"
        and not _is_loopback_host(parsed.hostname)
        and os.environ.get(INSECURE_HTTP_ENV, "").strip() != "1"
    ):
        raise ValueError(
            "Подключение к удалённому Control Center по http:// запрещено: токен узла передавался бы "
            "открытым текстом. Используйте https://"
        )
    return value


class NodeApiClient:
    def __init__(self, center_url: str, *, verify_tls: bool = True, timeout: float = 30) -> None:
        self.center_url = center_url.rstrip("/")
        try:
            validate_center_url(self.center_url)
            self._url_error = ""
        except ValueError as exc:
            self._url_error = str(exc)
        self.timeout = timeout
        self.context = None if verify_tls else ssl._create_unverified_context()

    def _post(self, path: str, payload: dict[str, Any], token: str = "") -> dict[str, Any]:
        if self._url_error:
            raise NodeApiError(self._url_error)
        data = json.dumps({"protocol_version": PROTOCOL_VERSION, **payload}, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(f"{self.center_url}{path}", data, headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=self.context) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            if exc.code == 401:
                # Do not expose the saved token or leave the operator with only
                # a raw HTTP code when the Control Center has revoked access.
                raise NodeAuthorizationError(
                    "Control Center отклонил сохранённый ключ Server Node (HTTP 401). "
                    "Проверьте регистрацию узла; если она удалена или ключ отозван, "
                    "создайте новый одноразовый код и зарегистрируйте узел заново."
                ) from exc
            error_type = NodeRegistrationConflict if exc.code == 409 and path.endswith("/register") else NodeApiError
            raise error_type(f"HTTP {exc.code}: {detail}") from exc
        except (OSError, ValueError) as exc:
            raise NodeApiError(str(exc)) from exc

    def register(self, identity: dict[str, Any], token: str) -> dict[str, Any]:
        return self._post("/api/v1/nodes/register", {**identity, "registration_token": token})

    def heartbeat(
        self,
        node_id: str,
        token: str,
        snapshot: dict[str, Any],
        *,
        events: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        payload = dict(snapshot)
        if events:
            payload["events"] = events[:100]
        result = self._post(f"/api/v1/nodes/{node_id}/heartbeat", payload, token)
        if not isinstance(result, dict):
            raise NodeApiError("Некорректный ответ heartbeat")
        return result

    def detach(self, node_id: str, token: str, reason: str = "") -> None:
        """Tell Control Center that this node deliberately stops its link."""
        self._post(f"/api/v1/nodes/{node_id}/detach", {"reason": reason[:500]}, token)

    def acknowledge(self, node_id: str, token: str, command_id: int, success: bool, result: str) -> None:
        self._post(
            f"/api/v1/nodes/{node_id}/commands/{command_id}/ack",
            {"success": success, "result": result}, token,
        )
