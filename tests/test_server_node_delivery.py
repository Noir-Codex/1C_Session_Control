from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from server_node.local_application import create_app
from server_node.storage import NodeConfig
from server_node.ui.routes import validate_live_session_target
from server_node.windows_service import local_ui_host
from shared.auth import ClusterCredentials


class RacStub:
    def __init__(self, clusters=None, sessions=None) -> None:
        self.clusters = clusters or [{"cluster": "cluster-1"}]
        self.sessions = sessions or [{
            "session": "session-1",
            "infobase": "base-1",
            "user-name": "Иванов",
            "host": "PC-01",
            "app-id": "1CV8C",
        }]
        self.calls: list[tuple[object, ...]] = []

    def list_clusters(self, endpoint: str):
        self.calls.append(("clusters", endpoint))
        return self.clusters

    def list_sessions(self, endpoint: str, cluster_id: str, username: str, password: str):
        self.calls.append(("sessions", endpoint, cluster_id, username))
        return self.sessions


class ServerNodeDeliveryTests(unittest.TestCase):
    def test_server_ui_defaults_to_loopback(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SESSION_CONTROL_SERVER_HOST", None)
            self.assertEqual(local_ui_host(), "127.0.0.1")

    def test_session_target_rejects_a_different_ras_endpoint_before_querying(self) -> None:
        rac = RacStub()
        with self.assertRaisesRegex(ValueError, "не принадлежит"):
            validate_live_session_target(
                rac,
                allowed_endpoint="127.0.0.1:1545",
                endpoint="SERVER-02:1545",
                cluster_id="cluster-1",
                session_id="session-1",
                username="admin",
                password="secret",
            )
        self.assertEqual(rac.calls, [])

    def test_session_target_rejects_a_stale_snapshot(self) -> None:
        rac = RacStub()
        with self.assertRaisesRegex(ValueError, "изменился"):
            validate_live_session_target(
                rac,
                allowed_endpoint="127.0.0.1:1545",
                endpoint="127.0.0.1:1545",
                cluster_id="cluster-1",
                session_id="session-1",
                username="admin",
                password="secret",
                expected={"infobase_id": "base-1", "user_name": "Петров"},
            )
        self.assertEqual(rac.calls[0], ("clusters", "127.0.0.1:1545"))
        self.assertEqual(rac.calls[1][0], "sessions")

    def test_session_target_accepts_only_the_current_matching_record(self) -> None:
        rac = RacStub()
        current = validate_live_session_target(
            rac,
            allowed_endpoint="127.0.0.1:1545",
            endpoint="127.0.0.1:1545",
            cluster_id="cluster-1",
            session_id="session-1",
            username="admin",
            password="secret",
            expected={"infobase_id": "base-1", "user_name": "Иванов", "host": "PC-01", "app_id": "1CV8C"},
        )
        self.assertEqual(current["session"], "session-1")
        self.assertEqual(rac.calls[0][0], "clusters")
        self.assertEqual(rac.calls[1][0], "sessions")

    def test_legacy_saved_cluster_credentials_are_ignored_by_the_service(self) -> None:
        class EmptyRac:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def list_clusters(self, _endpoint: str):
                return []

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"SESSION_CONTROL_NODE_DATA": directory}, clear=False):
                config_path = Path(directory) / "config" / "node.json"
                NodeConfig(
                    center_enabled=False,
                    rac_path=str(Path(os.__file__).resolve()),
                    ras_host="127.0.0.1",
                    ras_port=1545,
                    cluster_user="cluster-admin",
                    cluster_password="very-secret-cluster-password",
                ).save(config_path)
                # Simulate a config created by an older release that persisted
                # cluster credentials with DPAPI.
                legacy = json.loads(config_path.read_text(encoding="utf-8"))
                legacy["cluster_user"] = "cluster-admin"
                legacy["cluster_password"] = "dpapi:legacy-protected-secret"
                config_path.write_text(json.dumps(legacy), encoding="utf-8")
                stored = config_path.read_text(encoding="utf-8")
                self.assertIn("legacy-protected-secret", stored)

                app = create_app()

                async def scenario() -> None:
                    with patch("server_node.local_application.RacClient", EmptyRac), patch(
                        "server_node.local_application.configure_logging"
                    ):
                        async with app.router.lifespan_context(app):
                            self.assertIsNone(app.state.runtime_credentials)
                            self.assertIsNone(app.state.monitor._credentials)
                            saved = json.loads(config_path.read_text(encoding="utf-8"))
                            self.assertNotIn("cluster_user", saved)
                            self.assertNotIn("cluster_password", saved)
                            app.state.monitor.clear_credentials()
                            app.state.on_logout()
                            self.assertIsNone(app.state.monitor._credentials)

                asyncio.run(scenario())

    def test_cluster_credentials_are_not_included_in_heartbeat_payload(self) -> None:
        from server_node.runtime import ServerNodeRuntime

        class FakeApiClient:
            last_payload = None

            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def heartbeat(self, _node_id, _token, payload, *, events=None):
                FakeApiClient.last_payload = payload
                FakeApiClient.events = events
                return {}

        with tempfile.TemporaryDirectory() as directory:
            credentials = ClusterCredentials("cluster-admin", "very-secret-cluster-password")
            config_path = Path(directory) / "node.json"
            config = NodeConfig(
                node_id="node-1",
                center_url="https://control.example",
                node_token="node-token",
                center_enabled=True,
                cluster_user=credentials.username,
                cluster_password=credentials.password,
            )
            with patch("server_node.runtime.NodeConfig.load", return_value=config):
                runtime = ServerNodeRuntime(
                    config_path,
                    Path(directory),
                    snapshot_provider=lambda: {"last_updated": "now", "servers": [], "errors": []},
                    credentials_provider=lambda: credentials,
                )
            with patch("server_node.runtime.NodeApiClient", FakeApiClient):
                runtime.cycle()
            self.assertIsNotNone(FakeApiClient.last_payload)
            self.assertNotIn(credentials.password, json.dumps(FakeApiClient.last_payload))

    def test_runtime_does_not_fall_back_to_legacy_cluster_credentials(self) -> None:
        from server_node.runtime import ServerNodeRuntime

        with tempfile.TemporaryDirectory() as directory:
            config = NodeConfig(cluster_user="legacy-admin", cluster_password="legacy-secret")
            with patch("server_node.runtime.NodeConfig.load", return_value=config):
                runtime = ServerNodeRuntime(Path(directory) / "node.json", Path(directory))
            self.assertEqual(runtime._credentials(), ("", ""))

    def test_remote_termination_uses_supplied_reason_and_node_target(self) -> None:
        from server_node.runtime import ServerNodeRuntime

        with tempfile.TemporaryDirectory() as directory:
            runtime = ServerNodeRuntime(Path(directory) / "node.json", Path(directory))
            runtime.config.node_id = "node-target-1"
            runtime.config.node_token = "node-token"
            calls = []
            runtime._terminate = lambda *args: calls.append(args) or "terminated"
            refreshes = []
            runtime._refresh_command_snapshot = lambda: refreshes.append(True) or {
                "servers": [{
                    "endpoint": "127.0.0.1:1545",
                    "clusters": [{
                        "cluster": {"id": "cluster-1"},
                        "sessions": [{"id": "session-1", "infobase_id": "base-1"}],
                    }],
                }],
                "errors": [],
            }

            class FakeApiClient:
                def __init__(self) -> None:
                    self.acknowledgements = []

                def acknowledge(self, node_id, _token, command_id, success, result):
                    self.acknowledgements.append((node_id, command_id, success, result))

            client = FakeApiClient()
            runtime._commands(client, [{
                "id": 12,
                "type": "terminate_session",
                "payload": {
                    "session_id": "session-1",
                    "base_id": "base-1",
                    "endpoint": "127.0.0.1:1545",
                    "cluster_id": "cluster-1",
                    "reason": "  Закрытие   по обращению пользователя  ",
                },
            }])

            self.assertEqual(
                calls,
                [("127.0.0.1:1545", "cluster-1", "session-1", "Закрытие по обращению пользователя")],
            )
            self.assertEqual(refreshes, [True])
            self.assertEqual(client.acknowledgements[0][0:3], ("node-target-1", 12, True))

    def test_remote_termination_fails_when_fresh_snapshot_is_stale_or_unavailable(self) -> None:
        from server_node.runtime import ServerNodeRuntime

        command = {
            "id": 13,
            "type": "terminate_session",
            "payload": {
                "session_id": "session-1",
                "base_id": "base-1",
                "endpoint": "127.0.0.1:1545",
                "cluster_id": "cluster-1",
                "reason": "Заявка администратора",
            },
        }

        class FakeApiClient:
            def __init__(self) -> None:
                self.acknowledgements = []

            def acknowledge(self, node_id, _token, command_id, success, result):
                self.acknowledgements.append((node_id, command_id, success, result))

        stale_snapshot = {"servers": [{
            "endpoint": "127.0.0.1:1545",
            "clusters": [{
                "cluster": {"id": "cluster-1"},
                "sessions": [{"id": "session-1", "infobase_id": "different-base"}],
            }],
        }]}
        with tempfile.TemporaryDirectory() as directory:
            for refreshed_snapshot in (stale_snapshot, RuntimeError("RAS недоступен")):
                with self.subTest(refreshed_snapshot=type(refreshed_snapshot).__name__):
                    runtime = ServerNodeRuntime(Path(directory) / "node.json", Path(directory))
                    runtime.config.node_id = "node-target-1"
                    runtime.config.node_token = "node-token"
                    terminated = []
                    runtime._terminate = lambda *args: terminated.append(args)

                    def refresh(snapshot=refreshed_snapshot):
                        if isinstance(snapshot, Exception):
                            raise snapshot
                        return snapshot

                    runtime._refresh_command_snapshot = refresh
                    client = FakeApiClient()
                    runtime._commands(client, [command])

                    self.assertEqual(terminated, [])
                    self.assertEqual(client.acknowledgements[0][0:3], ("node-target-1", 13, False))


if __name__ == "__main__":
    unittest.main()
