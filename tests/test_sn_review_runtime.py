"""Server Node review regressions: RAC errors, commands, Control Center link."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from server_node.communication import (
    NodeApiClient,
    NodeApiError,
    NodeRegistrationConflict,
    validate_center_url,
)
from server_node.onec.parser import parse_records
from server_node.onec.rac import (
    RacAuthError,
    RacClient,
    RacConnectionError,
    RacError,
    RacTimeoutError,
    classify_rac_message,
    split_endpoint,
)
from server_node.runtime import CONTROL_FLAG, ServerNodeRuntime
from server_node.storage import NodeConfig, load_json, save_json
from shared.auth import ClusterCredentials


class FakeClient:
    def __init__(self) -> None:
        self.acks: list[tuple[int, bool, str]] = []
        self.fail_ack = False

    def acknowledge(self, _node_id, _token, command_id, success, result):
        if self.fail_ack:
            raise NodeApiError("network down")
        self.acks.append((command_id, success, result))


def _runtime(directory: Path, *, credentials=ClusterCredentials("admin", "s3cret"), creator=None, token="tok-1"):
    config = NodeConfig(node_id="node-1", node_token=token, center_url="https://cc.example")
    with patch("server_node.runtime.NodeConfig.load", return_value=config):
        return ServerNodeRuntime(
            directory / "node.json",
            directory,
            snapshot_provider=lambda: {"last_updated": "now", "servers": []},
            company_creator=creator,
            credentials_provider=lambda: credentials,
        )


class RacErrorTests(unittest.TestCase):
    def test_timeout_does_not_leak_password_and_is_transport_error(self) -> None:
        client = RacClient(Path("rac.exe"), timeout_seconds=1)
        command = ["rac.exe", "session", "list", "--cluster-pwd=TopSecret"]
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired(command, 1)):
            with self.assertRaises(RacTimeoutError) as caught:
                client.list_sessions("127.0.0.1:1545", "c1", "admin", "TopSecret")
        self.assertIsInstance(caught.exception, RacConnectionError)
        self.assertNotIn("TopSecret", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)

    def test_failed_output_is_scrubbed_and_classified(self) -> None:
        client = RacClient(Path("rac.exe"))
        result = subprocess.CompletedProcess([], 255, b"", "Администратор кластера не аутентифицирован TopSecret".encode("utf-8"))
        with patch("subprocess.run", return_value=result):
            with self.assertRaises(RacAuthError) as caught:
                client.list_infobases("127.0.0.1:1545", "c1", "admin", "TopSecret")
        self.assertNotIn("TopSecret", str(caught.exception))

    def test_classification(self) -> None:
        refused = ("Ошибка соединения с сервером: Ошибка сетевого доступа к серверу "
                   "(Windows Sockets - 10061(0x0000274D). Подключение не установлено)")
        self.assertIs(classify_rac_message(refused), RacConnectionError)
        self.assertIs(classify_rac_message("No connection could be made because the target machine actively refused it"), RacConnectionError)
        self.assertIs(classify_rac_message("Недостаточно прав пользователя"), RacAuthError)
        # A cluster UUID containing digits is not a socket error code.
        self.assertIs(classify_rac_message("Кластер 10061000-aaaa-bbbb-cccc-000000010061x не найден"), RacError)

    def test_split_endpoint(self) -> None:
        self.assertEqual(split_endpoint("127.0.0.1:1545"), ("127.0.0.1", 1545))
        self.assertEqual(split_endpoint("[::1]:1545"), ("::1", 1545))
        self.assertIsNone(split_endpoint("host"))
        self.assertIsNone(split_endpoint("host:99999"))

    def test_version_falls_back_to_path_when_rac_exe_lacks_the_switches(self) -> None:
        """Real rac.exe builds commonly reject both `--version` and `help` with a
        non-zero exit code (they only accept `host[:port] <command> ...`); the
        "about" page must still show a version instead of propagating that as an
        unhandled error."""
        client = RacClient(Path(r"C:\Program Files\1cv8\8.5.1.1343\bin\rac.exe"))
        failure = subprocess.CompletedProcess([], 1, b"", b"Invalid command line arguments")
        with patch("subprocess.run", return_value=failure):
            self.assertEqual(client.version(), "8.5.1.1343")

    def test_version_reports_unknown_when_path_has_no_version_component(self) -> None:
        client = RacClient(Path("/usr/bin/rac.exe"))
        failure = subprocess.CompletedProcess([], 1, b"", b"Invalid command line arguments")
        with patch("subprocess.run", return_value=failure):
            self.assertEqual(client.version(), "Не удалось определить")

    def test_version_prefers_the_real_cli_probe(self) -> None:
        client = RacClient(Path(r"C:\Program Files\1cv8\8.5.1.1343\bin\rac.exe"))
        success = subprocess.CompletedProcess([], 0, b"1C:Enterprise 8.5.1.1343\n", b"")
        with patch("subprocess.run", return_value=success):
            self.assertEqual(client.version(), "1C:Enterprise 8.5.1.1343")


class ParserTests(unittest.TestCase):
    def test_quoted_values_cr_only_and_bom(self) -> None:
        text = '﻿cluster : abc\rname : "Главный ""кластер"""\r\rcluster : def\rdescr : ""\r'
        self.assertEqual(parse_records(text), [
            {"cluster": "abc", "name": 'Главный "кластер"'},
            {"cluster": "def", "descr": ""},
        ])


class CommandTests(unittest.TestCase):
    def test_lost_ack_does_not_execute_command_twice(self) -> None:
        created: list[str] = []
        with tempfile.TemporaryDirectory() as directory:
            runtime = _runtime(Path(directory), creator=lambda name, bases: created.append(name) or 5)
            command = {"id": 3, "type": "create_company", "payload": {"name": "A", "bases": [{"endpoint": "e"}]}}
            client = FakeClient()
            client.fail_ack = True
            runtime._commands(client, [command])
            client.fail_ack = False
            runtime._commands(client, [command])
            self.assertEqual(created, ["A"])
            self.assertEqual(client.acks, [(3, True, "Компания создана локально (ID 5)")])

    def test_new_registration_token_starts_new_command_namespace(self) -> None:
        created: list[str] = []
        with tempfile.TemporaryDirectory() as directory:
            runtime = _runtime(Path(directory), creator=lambda name, bases: created.append(name) or 1)
            command = {"id": 1, "type": "create_company", "payload": {"name": "A", "bases": [{}]}}
            runtime._commands(FakeClient(), [command])
            runtime.config.node_token = "tok-2"
            runtime._commands(FakeClient(), [command])
            self.assertEqual(len(created), 2)

    def test_malformed_command_does_not_stop_others(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = _runtime(Path(directory))
            client = FakeClient()
            runtime._commands(client, [{"type": "refresh_state"}, "junk", {"id": True}, {"id": 9, "type": "refresh_state"}])
            self.assertEqual([item[0] for item in client.acks], [9])

    def test_apply_settings_rejects_unknown_keys(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = _runtime(Path(directory))
            client = FakeClient()
            runtime._commands(client, [{"id": 1, "type": "apply_settings", "payload": {"session_id": "x"}}])
            self.assertFalse(client.acks[0][1])
            self.assertNotIn("session_id", runtime.policy)
            runtime._commands(client, [{"id": 2, "type": "apply_settings", "payload": {"companies": []}}])
            self.assertTrue(client.acks[1][1])

    def test_terminate_without_login_fails_clearly_without_rac(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = _runtime(Path(directory), credentials=None)
            client = FakeClient()
            payload = {"endpoint": "127.0.0.1:1545", "cluster_id": "c", "base_id": "b", "session_id": "s"}
            with patch.object(runtime, "_refresh_command_snapshot") as refresh:
                runtime._commands(client, [{"id": 4, "type": "terminate_session", "payload": payload}])
            refresh.assert_not_called()
            self.assertFalse(client.acks[0][1])
            self.assertIn("входа администратора", client.acks[0][2])

    def test_foreign_target_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = _runtime(Path(directory))
            client = FakeClient()
            runtime._commands(client, [{"id": 5, "type": "refresh_state", "payload": {"target_id": "node-2"}}])
            self.assertFalse(client.acks[0][1])

    def test_failure_result_is_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = _runtime(Path(directory))
            runtime.company_creator = lambda *_: (_ for _ in ()).throw(RuntimeError("boom s3cret"))
            client = FakeClient()
            runtime._commands(client, [{"id": 6, "type": "create_company", "payload": {"name": "A", "bases": [{}]}}])
            self.assertNotIn("s3cret", client.acks[0][2])
            journal = json.loads((Path(directory) / "command_results.json").read_text(encoding="utf-8"))
            self.assertNotIn("s3cret", json.dumps(journal))

    def test_disable_control_stops_distributed_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = _runtime(Path(directory))
            runtime._commands(FakeClient(), [{"id": 7, "type": "disable_control", "payload": {}}])
            self.assertIs(runtime.policy[CONTROL_FLAG], False)
            runtime.policy["companies"] = [{
                "company_id": 1, "company_name": "A", "mode": "enforce", "control_enabled": True,
                "limit_active": True, "limit": 0,
                "bases": [{"endpoint": "e:1", "cluster_id": "c", "infobase_id": "b"}],
            }]
            snapshot = {"servers": [{"endpoint": "e:1", "clusters": [{"cluster": {"id": "c"}, "sessions": [
                {"id": "s1", "infobase_id": "b", "user_name": "u", "app_id": "1cv8c"}]}]}]}
            with patch.object(runtime, "_terminate") as terminate:
                runtime._enforce(snapshot, online=True, last_sync=None)
            terminate.assert_not_called()
            runtime._commands(FakeClient(), [{"id": 8, "type": "enable_control", "payload": {}}])
            with patch.object(runtime, "_terminate", return_value="ok") as terminate:
                runtime._enforce(snapshot, online=True, last_sync=None)
            terminate.assert_called_once()


class CenterLinkTests(unittest.TestCase):
    def test_validate_center_url(self) -> None:
        self.assertEqual(validate_center_url("https://cc.example/"), "https://cc.example")
        self.assertEqual(validate_center_url("http://127.0.0.1:8000"), "http://127.0.0.1:8000")
        with self.assertRaises(ValueError):
            validate_center_url("http://cc.example")
        with self.assertRaises(ValueError):
            validate_center_url("file:///etc/passwd")

    def test_client_refuses_plain_http_to_remote_center(self) -> None:
        with patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(NodeApiError):
                NodeApiClient("http://cc.example").heartbeat("n", "t", {})
        urlopen.assert_not_called()

    def test_registration_conflict_has_clear_message(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = _runtime(Path(directory), token="")
            runtime.config.registration_token = "CODE"
            client = MagicMock()
            client.register.side_effect = NodeRegistrationConflict("HTTP 409: used")
            with self.assertRaises(NodeApiError) as caught:
                runtime._register(client)
            self.assertIn("новый код", str(caught.exception))
            self.assertEqual(runtime.config.registration_token, "CODE")

    def test_http_409_on_register_maps_to_conflict(self) -> None:
        error = urllib.error.HTTPError("u", 409, "Conflict", {}, io.BytesIO(b"used"))
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(NodeRegistrationConflict):
                NodeApiClient("https://cc.example").register({}, "code")

    def test_registration_adopts_assigned_node_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = _runtime(Path(directory), token="")
            runtime.config.registration_token = "CODE"
            client = MagicMock()
            client.register.return_value = {"node_id": "node-9", "node_token": "new"}
            with patch.object(runtime.config, "save"):
                runtime._register(client)
            self.assertEqual((runtime.config.node_id, runtime.config.node_token), ("node-9", "new"))


class StorageTests(unittest.TestCase):
    def test_save_json_retries_transient_sharing_violation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "status.json"
            original = Path.replace
            calls = {"n": 0}

            def flaky(self, other):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise PermissionError("in use")
                return original(self, other)

            with patch.object(Path, "replace", flaky):
                save_json(target, {"ok": True})
            self.assertEqual(load_json(target, None), {"ok": True})
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])


class WindowsServiceTests(unittest.TestCase):
    def test_scm_start_hosts_service_instead_of_printing_usage(self) -> None:
        servicemanager = types.SimpleNamespace(Initialize=MagicMock(), PrepareToHostSingle=MagicMock(),
                                               StartServiceCtrlDispatcher=MagicMock())
        serviceutil = types.SimpleNamespace(HandleCommandLine=MagicMock())
        with patch.dict(sys.modules, {"servicemanager": servicemanager, "win32serviceutil": serviceutil}):
            from server_node.windows_service import run_service_command

            run_service_command(object, ["node.exe"])
            servicemanager.StartServiceCtrlDispatcher.assert_called_once()
            serviceutil.HandleCommandLine.assert_not_called()
            run_service_command(object, ["node.exe", "--startup", "auto", "install"])
            serviceutil.HandleCommandLine.assert_called_once()


class InstallerTests(unittest.TestCase):
    def test_startup_option_precedes_install_command(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "installer" / "windows" / "server-node.iss").read_text(encoding="utf-8-sig")
        self.assertIn('"--service --startup auto install"', script)
        self.assertNotIn("install --startup auto", script)
        self.assertIn("PrepareToInstall", script)


if __name__ == "__main__":
    unittest.main()
