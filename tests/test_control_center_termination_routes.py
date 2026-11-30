from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from urllib.parse import urlencode

from control_center.ui.routes import send_agent_command, send_node_command
from shared.auth import ClusterCredentials, CredentialStore


class CommandStore:
    def __init__(self) -> None:
        self.queued: list[tuple[str, str, dict[str, str]]] = []

    def queue_command(self, target_id: str, command_type: str, payload: dict[str, str]) -> None:
        self.queued.append((target_id, command_type, dict(payload)))


class FormRequest:
    def __init__(self, app: SimpleNamespace, token: str, values: dict[str, str]) -> None:
        self.app = app
        self.cookies = {"cc-auth": token}
        self.headers = {"content-type": "application/x-www-form-urlencoded"}
        self._body = urlencode(values).encode("utf-8")

    async def body(self) -> bytes:
        return self._body


def _request() -> tuple[FormRequest, CommandStore, CommandStore]:
    credentials = CredentialStore()
    token = credentials.create(ClusterCredentials("admin", "secret"))
    nodes = CommandStore()
    agents = CommandStore()
    app = SimpleNamespace(state=SimpleNamespace(
        credentials=credentials,
        auth_cookie_name="cc-auth",
        nodes=nodes,
        agents=agents,
        events=None,
    ))
    return FormRequest(app, token, {}), nodes, agents


class ControlCenterTerminationRouteTests(unittest.TestCase):
    def test_agent_restart_monitoring_command_is_targeted_and_queued(self) -> None:
        request, _nodes, agents = _request()
        request._body = urlencode({
            "target_id": "agent-1",
            "command_type": "restart_monitoring",
        }).encode("utf-8")

        response = asyncio.run(send_agent_command(request, "agent-1"))

        self.assertEqual(response.status_code, 303)
        self.assertEqual(agents.queued, [("agent-1", "restart_monitoring", {})])

    def test_node_termination_preserves_endpoint_cluster_base_session_and_reason(self) -> None:
        request, nodes, _agents = _request()
        request._body = urlencode({
            "target_id": "node-1",
            "command_type": "terminate_session",
            "endpoint": "10.0.0.10:1545",
            "cluster_id": "cluster-1",
            "base_id": "base-1",
            "session_id": "session-1",
            "reason": "Администратор подтвердил завершение",
        }).encode("utf-8")

        response = asyncio.run(send_node_command(request, "node-1"))

        self.assertEqual(response.status_code, 303)
        self.assertEqual(nodes.queued, [(
            "node-1",
            "terminate_session",
            {
                "endpoint": "10.0.0.10:1545",
                "cluster_id": "cluster-1",
                "base_id": "base-1",
                "session_id": "session-1",
                "reason": "Администратор подтвердил завершение",
            },
        )])

    def test_agent_termination_preserves_base_session_and_reason(self) -> None:
        request, _nodes, agents = _request()
        request._body = urlencode({
            "target_id": "agent-1",
            "command_type": "terminate_session",
            "base_id": "file-base-1",
            "session_id": "process:42",
            "reason": "Администратор подтвердил завершение",
        }).encode("utf-8")

        response = asyncio.run(send_agent_command(request, "agent-1"))

        self.assertEqual(response.status_code, 303)
        self.assertEqual(agents.queued, [(
            "agent-1",
            "terminate_session",
            {
                "base_id": "file-base-1",
                "session_id": "process:42",
                "reason": "Администратор подтвердил завершение",
            },
        )])

    def test_termination_without_reason_or_target_match_is_rejected(self) -> None:
        request, nodes, agents = _request()
        request._body = urlencode({
            "target_id": "node-1",
            "command_type": "terminate_session",
            "endpoint": "10.0.0.10:1545",
            "cluster_id": "cluster-1",
            "base_id": "base-1",
            "session_id": "session-1",
        }).encode("utf-8")
        response = asyncio.run(send_node_command(request, "node-1"))
        self.assertIn("error=", response.headers["location"])

        request._body = urlencode({
            "target_id": "agent-elsewhere",
            "command_type": "terminate_session",
            "base_id": "file-base-1",
            "session_id": "process:42",
            "reason": "Target mismatch",
        }).encode("utf-8")
        response = asyncio.run(send_agent_command(request, "agent-1"))
        self.assertIn("error=", response.headers["location"])
        self.assertEqual(nodes.queued, [])
        self.assertEqual(agents.queued, [])


if __name__ == "__main__":
    unittest.main()
