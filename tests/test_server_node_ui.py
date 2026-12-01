from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.responses import HTMLResponse

from server_node.local_application import create_app
from server_node.local_config import ConfigurationError, RasServer
from server_node.onec.rac import RacError
from server_node.storage import NodeConfig
from server_node.ui.routes import _local_recovery_mode, about_page, health, overview, validate_credentials
from shared.auth import ClusterCredentials


class ServerNodeUiTests(unittest.TestCase):
    def test_login_checks_every_cluster_in_parallel_without_persisting_credentials(self) -> None:
        servers = (
            RasServer("RAS A", "127.0.0.1", 1545),
            RasServer("RAS B", "127.0.0.1", 1546),
        )
        expected_clusters = {
            ("127.0.0.1:1545", "cluster-a"),
            ("127.0.0.1:1545", "cluster-b"),
            ("127.0.0.1:1546", "cluster-c"),
            ("127.0.0.1:1546", "cluster-d"),
        }
        barrier = threading.Barrier(len(expected_clusters))
        checked: list[tuple[str, str, str, str]] = []
        checked_lock = threading.Lock()

        class FakeRac:
            def list_clusters(self, endpoint: str) -> list[dict[str, str]]:
                return [{"cluster": cluster_id} for address, cluster_id in expected_clusters if address == endpoint]

            def list_infobases(self, endpoint: str, cluster_id: str, username: str, password: str):
                with checked_lock:
                    checked.append((endpoint, cluster_id, username, password))
                # All four calls must overlap; serial validation breaks this barrier.
                barrier.wait(timeout=2)
                return []

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "node.json"
            NodeConfig(name="unchanged config").save(config_path)
            original_config = config_path.read_bytes()
            application = SimpleNamespace(
                state=SimpleNamespace(
                    settings=SimpleNamespace(servers=servers),
                    rac=FakeRac(),
                    config_path=config_path,
                    runtime_credentials=None,
                )
            )
            credentials = ClusterCredentials("cluster-admin", "secret")

            validate_credentials(application, credentials)

            self.assertEqual(
                {(endpoint, cluster_id) for endpoint, cluster_id, _user, _password in checked},
                expected_clusters,
            )
            self.assertEqual(
                {(username, password) for _endpoint, _cluster_id, username, password in checked},
                {(credentials.username, credentials.password)},
            )
            self.assertEqual(config_path.read_bytes(), original_config)
            self.assertIsNone(application.state.runtime_credentials)

    def test_login_rejects_credentials_if_any_cluster_denies_them(self) -> None:
        cluster_ids = ("cluster-ok", "cluster-denied", "cluster-also-checked")
        checked: list[str] = []

        class FakeRac:
            def list_clusters(self, _endpoint: str) -> list[dict[str, str]]:
                return [{"cluster": cluster_id} for cluster_id in cluster_ids]

            def list_infobases(self, _endpoint: str, cluster_id: str, _username: str, _password: str):
                checked.append(cluster_id)
                if cluster_id == "cluster-denied":
                    raise RacError("invalid administrator credentials")
                return []

        application = SimpleNamespace(
            state=SimpleNamespace(
                settings=SimpleNamespace(servers=(RasServer("RAS", "127.0.0.1"),)),
                rac=FakeRac(),
            )
        )
        with self.assertRaisesRegex(RacError, "invalid administrator credentials"):
            validate_credentials(application, ClusterCredentials("admin", "wrong"))
        self.assertCountEqual(checked, cluster_ids)

    def test_login_rejects_empty_cluster_ids(self) -> None:
        class FakeRac:
            def list_clusters(self, _endpoint: str) -> list[dict[str, str]]:
                return [{"cluster": ""}, {}]

            def list_infobases(self, *_args):
                raise AssertionError("credentials must not be accepted without a cluster ID")

        application = SimpleNamespace(
            state=SimpleNamespace(
                settings=SimpleNamespace(servers=(RasServer("RAS", "127.0.0.1"),)),
                rac=FakeRac(),
            )
        )
        with self.assertRaisesRegex(ValueError, "доступных кластеров"):
            validate_credentials(application, ClusterCredentials("admin", "secret"))

    def test_login_redacts_password_from_rac_command_errors(self) -> None:
        class FakeRac:
            def list_clusters(self, _endpoint: str) -> list[dict[str, str]]:
                return [{"cluster": "cluster-1"}]

            def list_infobases(self, _endpoint: str, _cluster_id: str, _username: str, password: str):
                raise RacError(f"timeout running --cluster-pwd={password}")

        application = SimpleNamespace(
            state=SimpleNamespace(
                settings=SimpleNamespace(servers=(RasServer("RAS", "127.0.0.1"),)),
                rac=FakeRac(),
            )
        )
        password = "cluster-secret"
        with self.assertRaises(RacError) as raised:
            validate_credentials(application, ClusterCredentials("admin", password))
        self.assertNotIn(password, str(raised.exception))
        self.assertIn("***", str(raised.exception))

    def test_ras_connection_refusal_is_distinguished_from_bad_credentials(self) -> None:
        class OfflineRac:
            def list_clusters(self, _endpoint: str) -> list[dict[str, str]]:
                raise RacError(
                    "[WinError 10061] Подключение не установлено, т.к. конечный компьютер отверг запрос"
                )

        application = SimpleNamespace(
            state=SimpleNamespace(
                settings=SimpleNamespace(servers=(RasServer("RAS", "127.0.0.1"),)),
                rac=OfflineRac(),
                ras_unavailable=False,
            )
        )

        with self.assertRaises(RacError) as raised:
            validate_credentials(application, ClusterCredentials("admin", "secret"))

        self.assertIn("RAS 127.0.0.1:1545 недоступен", str(raised.exception))
        self.assertIn("Учётные данные не проверялись", str(raised.exception))
        self.assertTrue(application.state.ras_unavailable)

    def test_invalid_credentials_do_not_enable_ras_recovery(self) -> None:
        class RejectingRac:
            def list_clusters(self, _endpoint: str) -> list[dict[str, str]]:
                return [{"cluster": "cluster-1"}]

            def list_infobases(self, *_args):
                raise RacError("invalid administrator credentials")

        application = SimpleNamespace(
            state=SimpleNamespace(
                settings=SimpleNamespace(servers=(RasServer("RAS", "127.0.0.1"),)),
                rac=RejectingRac(),
                ras_unavailable=False,
            )
        )

        with self.assertRaisesRegex(RacError, "invalid administrator credentials"):
            validate_credentials(application, ClusterCredentials("admin", "wrong"))

        self.assertFalse(application.state.ras_unavailable)

    def test_anonymous_ras_recovery_is_limited_to_loopback(self) -> None:
        application = SimpleNamespace(
            state=SimpleNamespace(
                settings=SimpleNamespace(rac_error=""),
                ras_unavailable=True,
            )
        )
        local_request = SimpleNamespace(
            app=application,
            client=SimpleNamespace(host="127.0.0.1"),
        )
        remote_request = SimpleNamespace(
            app=application,
            client=SimpleNamespace(host="192.168.1.25"),
        )

        self.assertTrue(_local_recovery_mode(local_request))
        self.assertFalse(_local_recovery_mode(remote_request))

    def test_about_shows_rac_version_when_available(self) -> None:
        config = NodeConfig(node_id="node-about", name="Test Node")
        rac = SimpleNamespace(version=lambda: "RAC 8.3.25")
        rendered = AsyncMock(return_value=HTMLResponse("about"))
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    config_path=Path("node.json"),
                    settings=SimpleNamespace(
                        rac_error="", rac_path=Path("rac.exe"), command_timeout_seconds=30,
                    ),
                )
            )
        )
        with patch("server_node.ui.routes.NodeConfig.load", return_value=config), patch(
            "server_node.ui.routes.RacClient", return_value=rac
        ) as rac_client, patch("server_node.ui.routes.render_page", rendered):
            response = asyncio.run(about_page(request))

        self.assertEqual(response.body, b"about")
        self.assertLessEqual(rac_client.call_args.kwargs["timeout_seconds"], 2.0)
        self.assertEqual(rendered.await_args.kwargs["extra"]["rac_version"], "RAC 8.3.25")

    def test_about_still_renders_when_rac_version_fails(self) -> None:
        config = NodeConfig(node_id="node-about", name="Test Node")

        def failed_version() -> str:
            raise RacError("RAC version probe failed")

        rendered = AsyncMock(return_value=HTMLResponse("about"))
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    config_path=Path("node.json"),
                    settings=SimpleNamespace(
                        rac_error="", rac_path=Path("rac.exe"), command_timeout_seconds=30,
                    ),
                )
            )
        )
        with patch("server_node.ui.routes.NodeConfig.load", return_value=config), patch(
            "server_node.ui.routes.RacClient", return_value=SimpleNamespace(version=failed_version)
        ), patch("server_node.ui.routes.render_page", rendered):
            response = asyncio.run(about_page(request))

        self.assertEqual(response.body, b"about")
        self.assertEqual(rendered.await_args.kwargs["extra"]["rac_version"], "Не удалось определить")

    def test_about_returns_promptly_when_rac_version_times_out(self) -> None:
        config = NodeConfig(node_id="node-about", name="Test Node")
        version_started = threading.Event()
        release_version = threading.Event()
        version_finished = threading.Event()

        def slow_version() -> str:
            version_started.set()
            try:
                release_version.wait(timeout=2)
                return "late version"
            finally:
                version_finished.set()

        async def render_while_rac_is_still_running(*_args, **_kwargs):
            self.assertTrue(version_started.wait(timeout=1), "RAC version probe should have started")
            self.assertFalse(version_finished.is_set(), "About must render before the slow RAC probe ends")
            return HTMLResponse("about")

        rendered = AsyncMock(side_effect=render_while_rac_is_still_running)
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    config_path=Path("node.json"),
                    settings=SimpleNamespace(
                        rac_error="", rac_path=Path("rac.exe"), command_timeout_seconds=30,
                    ),
                )
            )
        )
        with patch("server_node.ui.routes.NodeConfig.load", return_value=config), patch(
            "server_node.ui.routes.RacClient", return_value=SimpleNamespace(version=slow_version)
        ), patch("server_node.ui.routes.ABOUT_RAC_VERSION_MAX_WAIT_SECONDS", 0.01), patch(
            "server_node.ui.routes.render_page", rendered
        ):
            try:
                response = asyncio.run(about_page(request))
            finally:
                release_version.set()

        self.assertEqual(response.body, b"about")
        self.assertEqual(rendered.await_args.kwargs["extra"]["rac_version"], "Не удалось определить")
        self.assertTrue(version_finished.wait(timeout=1))

    def test_local_ui_runs_without_control_center(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            previous = os.environ.get("SESSION_CONTROL_NODE_DATA")
            os.environ["SESSION_CONTROL_NODE_DATA"] = directory
            try:
                config_path = Path(directory) / "config" / "node.json"
                NodeConfig(
                    name="Standalone Node",
                    center_url="",
                    center_enabled=False,
                    rac_path=sys.executable,
                ).save(config_path)
                app = create_app()

                async def scenario() -> None:
                    async with app.router.lifespan_context(app):
                        response = await health(SimpleNamespace(app=app))
                        self.assertEqual(response["mode"], "SELECTIVE_CONTROL")
                        self.assertFalse(response["center_configured"])
                        self.assertIsNone(app.state.node_link.thread)
                self.assertEqual(app.title, "1C Session Control — Server Node")

                asyncio.run(scenario())
            finally:
                if previous is None:
                    os.environ.pop("SESSION_CONTROL_NODE_DATA", None)
                else:
                    os.environ["SESSION_CONTROL_NODE_DATA"] = previous

    def test_first_run_without_rac_starts_panel_with_recoverable_settings(self) -> None:
        class EmptyRac:
            def __init__(self, *_args, **_kwargs):
                pass

        with tempfile.TemporaryDirectory() as directory:
            previous = os.environ.get("SESSION_CONTROL_NODE_DATA")
            os.environ["SESSION_CONTROL_NODE_DATA"] = directory
            try:
                app = create_app()

                async def scenario() -> None:
                    with patch(
                        "server_node.local_application._find_rac",
                        side_effect=ConfigurationError("rac.exe отсутствует"),
                    ), patch("server_node.local_application.RacClient", EmptyRac), patch(
                        "server_node.local_application.configure_logging"
                    ):
                        async with app.router.lifespan_context(app):
                            self.assertIsNone(app.state.runtime_credentials)
                            self.assertIsNone(app.state.monitor._credentials)
                            self.assertIn("rac.exe отсутствует", app.state.settings.rac_error)
                            config_path = Path(directory) / "config" / "node.json"
                            first_id = NodeConfig.load(config_path).node_id
                            self.assertTrue(first_id)

                            from starlette.requests import Request

                            request = Request({
                                "type": "http",
                                "method": "GET",
                                "path": "/settings",
                                "query_string": b"",
                                "headers": [],
                                "client": ("127.0.0.1", 12345),
                                "app": app,
                            })
                            response = await overview(request)
                            self.assertEqual(response.status_code, 200)
                            self.assertIn("Настройки Server Node", response.body.decode("utf-8"))
                            self.assertEqual(NodeConfig.load(config_path).node_id, first_id)

                asyncio.run(scenario())
            finally:
                if previous is None:
                    os.environ.pop("SESSION_CONTROL_NODE_DATA", None)
                else:
                    os.environ["SESSION_CONTROL_NODE_DATA"] = previous


if __name__ == "__main__":
    unittest.main()
