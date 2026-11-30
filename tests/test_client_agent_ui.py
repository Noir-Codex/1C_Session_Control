from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from client_agent.agent_ui import AgentUiApi
from client_agent.ipc import consume_service_sync
from client_agent.setup_gui import SetupApi
from client_agent.storage.config import AgentConfig
from client_agent.tray import exit_tray, icon_state


class ClientAgentUiTests(unittest.TestCase):
    def setUp(self) -> None:
        storage_patches = patch.multiple(
            "client_agent.storage.config",
            protect=lambda value: value,
            unprotect=lambda value: value,
            restrict_windows_private_file=lambda path: None,
        )
        storage_patches.start()
        self.addCleanup(storage_patches.stop)

    def test_tray_state_maps_healthy_warning_error_connecting_and_offline(self) -> None:
        updated_at = datetime.now(timezone.utc).isoformat()
        cases = {
            "ONLINE": "online",
            "WARNING": "warning",
            "ERROR": "error",
            "CONNECTING": "connecting",
            "OFFLINE": "offline",
            "DISABLED": "offline",
        }
        for status, expected in cases.items():
            with self.subTest(status=status):
                self.assertEqual(
                    icon_state({"connection_state": status, "updated_at": updated_at}, "running"),
                    expected,
                )
        self.assertEqual(icon_state({"connection_state": "ONLINE", "updated_at": updated_at}, "stopped"), "offline")

    def test_tray_exit_stops_only_the_icon(self) -> None:
        icon = Mock()
        exit_tray(icon)
        icon.stop.assert_called_once_with()

    def test_manual_sync_signals_running_service_without_starting_another_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp)
            api = AgentUiApi(data_dir)
            with patch("client_agent.agent_ui.query_service_state", return_value="running"):
                result = api.manual_sync()
            self.assertTrue(result["ok"])
            self.assertTrue(consume_service_sync(data_dir))

    def test_manual_sync_is_rejected_when_service_is_not_running(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp)
            api = AgentUiApi(data_dir)
            with patch("client_agent.agent_ui.query_service_state", return_value="stopped"):
                result = api.manual_sync()
            self.assertFalse(result["ok"])
            self.assertFalse(consume_service_sync(data_dir))

    def test_snapshot_details_are_hidden_from_non_administrators(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp)
            (data_dir / "status.json").write_text(json.dumps({"base_count": 1, "session_count": 1}), encoding="utf-8")
            (data_dir / "snapshot.json").write_text(
                json.dumps({"bases": [{"name": "Sensitive"}], "sessions": [{"user_name": "User"}]}),
                encoding="utf-8",
            )
            api = AgentUiApi(data_dir)
            with (
                patch("client_agent.agent_ui.is_user_admin", return_value=False),
                patch("client_agent.agent_ui.query_service_state", return_value="running"),
            ):
                result = api.snapshot()
            self.assertFalse(result["details_available"])
            self.assertEqual(result["snapshot"]["bases"], [])
            self.assertEqual(result["status"]["base_count"], 1)

    def test_settings_save_multiple_roots_and_monitoring_options(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = data_dir / "config" / "agent.json"
            config = AgentConfig(
                agent_id="agent-1",
                server_url="https://center.example.test",
                agent_token="existing-token",
            )
            api = SetupApi(config, config_path, data_dir)
            with (
                patch("client_agent.storage.config.restrict_windows_private_file"),
                patch("client_agent.setup_gui.is_service_running", return_value=False),
                patch("client_agent.setup_gui.set_service_startup", return_value=False),
            ):
                result = api.save({
                    "server_url": "https://center.example.test",
                    "registration_token": "",
                    "name": "PC-01",
                    "base_roots": "C:/Bases\nD:/Work/Bases",
                    "verify_tls": True,
                    "auto_discover_bases": True,
                    "monitor_interval_seconds": "7",
                    "heartbeat_interval": "30",
                    "auto_reconnect": False,
                    "start_with_windows": False,
                })
            self.assertTrue(result["ok"])
            self.assertEqual(api.config.base_roots, ["C:/Bases", "D:/Work/Bases"])
            self.assertEqual(api.config.monitor_interval_seconds, 7)
            self.assertEqual(api.config.heartbeat_interval, 30)
            self.assertFalse(api.config.auto_reconnect)
            self.assertFalse(api.config.start_with_windows)
            self.assertTrue(config_path.is_file())

    def test_settings_warn_when_transport_is_not_secure(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = data_dir / "config" / "agent.json"
            config = AgentConfig(agent_id="agent-1", server_url="http://center.example.test", agent_token="existing")
            api = SetupApi(config, config_path, data_dir)
            with (
                patch("client_agent.storage.config.restrict_windows_private_file"),
                patch("client_agent.setup_gui.is_service_running", return_value=False),
            ):
                result = api.save({
                    "server_url": "http://center.example.test",
                    "registration_token": "",
                    "name": "PC-01",
                    "base_roots": "",
                    "verify_tls": True,
                    "auto_discover_bases": True,
                    "monitor_interval_seconds": "5",
                    "heartbeat_interval": "15",
                    "auto_reconnect": True,
                    "start_with_windows": True,
                })
            self.assertTrue(result["ok"])
            self.assertTrue(result["warning"])
            self.assertIn("HTTP", result["message"])


if __name__ == "__main__":
    unittest.main()
