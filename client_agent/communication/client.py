from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from typing import Any

from shared import PROTOCOL_VERSION


class AgentApiError(RuntimeError):
    pass


class AgentApiClient:
    def __init__(self, server_url: str, *, verify_tls: bool = True, timeout: float = 15) -> None:
        self.server_url = server_url.rstrip("/")
        self.timeout = timeout
        self.ssl_context = None if verify_tls else ssl._create_unverified_context()

    def _post(self, path: str, payload: dict[str, Any], token: str = "") -> dict[str, Any]:
        body = json.dumps({"protocol_version": PROTOCOL_VERSION, **payload}, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(f"{self.server_url}{path}", body, headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=self.ssl_context) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # Server error bodies may reflect request data. Keep secrets out of
            # status.json and the user-readable agent log.
            raise AgentApiError(f"HTTP {exc.code}") from exc
        except (OSError, ValueError) as exc:
            raise AgentApiError(str(exc)) from exc

    def test_connection(self) -> dict[str, Any]:
        if not self.server_url.startswith(("http://", "https://")):
            raise AgentApiError("Адрес должен начинаться с http:// или https://")
        request = urllib.request.Request(
            f"{self.server_url}/health",
            headers={"Accept": "application/json"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=self.ssl_context) as response:
                payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, dict) or payload.get("status") != "ok":
                    raise AgentApiError("Центральный сервер ответил, но не подтвердил состояние API")
                return payload
        except urllib.error.HTTPError as exc:
            raise AgentApiError(f"Центральный API ответил HTTP {exc.code}") from exc
        except (OSError, ValueError) as exc:
            raise AgentApiError(str(exc)) from exc

    def register(self, identity: dict[str, Any], registration_token: str) -> dict[str, Any]:
        return self._post("/api/v1/agents/register", {**identity, "registration_token": registration_token})

    def heartbeat(
        self,
        agent_id: str,
        agent_token: str,
        snapshot: dict[str, Any],
        events: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        payload = dict(snapshot)
        if events:
            payload["events"] = events[:100]
        response = self._post(f"/api/v1/agents/{agent_id}/heartbeat", payload, agent_token)
        if not isinstance(response, dict):
            raise AgentApiError("Центральный API вернул некорректный ответ heartbeat")
        return response

    def acknowledge(self, agent_id: str, agent_token: str, command_id: int, success: bool, result: str) -> None:
        self._post(
            f"/api/v1/agents/{agent_id}/commands/{command_id}/ack",
            {"success": success, "result": result},
            agent_token,
        )

