from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from client_agent.communication.client import AgentApiClient, AgentApiError
from client_agent.core.runtime import AgentRuntime
from client_agent.ipc import consume_service_sync, request_service_sync
from client_agent.platform.base import PlatformServices
from client_agent.platform.windows import WindowsProcessManager
from client_agent.storage.config import AgentConfig, load_json
from shared.protocol import ComponentEvent


class FakeProcesses:
    def __init__(self, sessions: list[dict] | None = None) -> None:
        self.sessions = sessions or []
        self.terminated: list[int] = []
        self.expected_sessions: list[dict] = []
        self.refresh_error: Exception | None = None
        self.termination_error: Exception | None = None
        self.refresh_count = 0

    def get_1c_processes(self) -> list[dict]:
        self.refresh_count += 1
        if self.refresh_error:
            raise self.refresh_error
        return list(self.sessions)

    def terminate_process(self, process_id: int, expected_session: dict) -> None:
        if self.termination_error:
            raise self.termination_error
        if int(expected_session.get("process_id", -1)) != process_id:
            raise RuntimeError("Target PID mismatch")
        self.terminated.append(process_id)
        self.expected_sessions.append(dict(expected_session))


class FakeFileBases:
    def discover_bases(self, roots, sessions):
        if not roots:
            return []
        return [{"base_id": "base-1", "name": "Бухгалтерия", "path": str(roots[0]), "available": True}]


class FakeSystem:
    def snapshot(self) -> dict[str, str]:
        return {
            "hostname": "PC-01",
            "ip_address": "10.0.0.5",
            "os_type": "windows",
            "os_version": "Windows Test",
            "architecture": "AMD64",
        }


class FakePaths:
    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir

    def data_dir(self) -> Path:
        return self._data_dir

    def user_dir(self) -> Path:
        return self._data_dir / "user"


class FakePlatform(PlatformServices):
    def __init__(self, data_dir: Path, sessions: list[dict] | None = None) -> None:
        process_manager = FakeProcesses(sessions)
        super().__init__(process_manager, FakeFileBases(), FakeSystem(), FakePaths(data_dir))
        object.__setattr__(self, "process_manager", process_manager)


class FakeApiClient:
    def __init__(self, *, token: str = "agent-token", policy: dict | None = None, failure: Exception | None = None) -> None:
        self.token = token
        self.policy = policy or {}
        self.failure = failure
        self.register_calls: list[tuple[dict, str]] = []
        self.heartbeat_calls: list[tuple[str, str, dict, list[dict]]] = []
        self.acknowledgements: list[tuple] = []

    def register(self, identity: dict, registration_token: str) -> dict:
        self.register_calls.append((identity, registration_token))
        return {"agent_token": self.token}

    def heartbeat(
        self,
        agent_id: str,
        agent_token: str,
        snapshot: dict,
        events: list[dict] | None = None,
    ) -> dict:
        self.heartbeat_calls.append((agent_id, agent_token, snapshot, list(events or [])))
        if self.failure:
            raise self.failure
        return {"policy": dict(self.policy)}

    def acknowledge(self, agent_id: str, agent_token: str, command_id: int, success: bool, result: str) -> None:
        self.acknowledgements.append((agent_id, agent_token, command_id, success, result))


class ClientAgentRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        storage_patches = patch.multiple(
            "client_agent.storage.config",
            protect=lambda value: value,
            unprotect=lambda value: value,
            restrict_windows_private_file=lambda path: None,
        )
        storage_patches.start()
        self.addCleanup(storage_patches.stop)

    def _write_config(self, data_dir: Path, **updates) -> Path:
        config_path = data_dir / "config" / "agent.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config = {
            "agent_id": "agent-1",
            "name": "PC-01",
            "server_url": "https://center.example.test",
            "registration_token": "",
            "agent_token": "client-token",
            "heartbeat_interval": 15,
            "monitor_interval_seconds": 5,
            "base_roots": ["C:/Bases"],
            "auto_discover_bases": True,
            "auto_reconnect": True,
            "start_with_windows": True,
            "verify_tls": True,
        }
        config.update(updates)
        config_path.write_text(json.dumps(config), encoding="utf-8")
        return config_path

    def test_offline_cycle_persists_fresh_local_snapshot_and_last_successful_sync(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            data_dir.mkdir(exist_ok=True)
            (data_dir / "status.json").write_text(json.dumps({"last_sync": "2026-11-01T10:00:00+00:00"}), encoding="utf-8")
            platform = FakePlatform(data_dir, [{
                "session_id": "process:42",
                "process_id": 42,
                "base_id": "base-1",
                "base_name": "Бухгалтерия",
                "user_name": "Иванов",
                "started_at": "2026-11-01T09:00:00+00:00",
            }])
            api = FakeApiClient(failure=AgentApiError("connection refused"))
            runtime = AgentRuntime(platform, config_path)

            with (
                patch("client_agent.storage.config.restrict_windows_private_file"),
                patch("client_agent.core.runtime.AgentApiClient", return_value=api),
            ):
                runtime.cycle(force_network=True)

            status = load_json(data_dir / "status.json", {})
            snapshot = load_json(data_dir / "snapshot.json", {})
            self.assertEqual(status["connection_state"], "OFFLINE")
            self.assertEqual(status["last_sync"], "2026-11-01T10:00:00+00:00")
            self.assertEqual(status["session_count"], 1)
            self.assertEqual(snapshot["sessions"][0]["session_id"], "process:42")
            self.assertEqual(snapshot["bases"][0]["name"], "Бухгалтерия")

    def test_registration_exchanges_code_for_agent_token_and_persists_it(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(
                data_dir,
                registration_token="one-time",
                agent_token="",
            )
            runtime = AgentRuntime(FakePlatform(data_dir), config_path)
            api = FakeApiClient()

            with (
                patch("client_agent.storage.config.restrict_windows_private_file"),
                patch("client_agent.core.runtime.AgentApiClient", return_value=api),
            ):
                runtime.cycle(force_network=True)

            saved = AgentConfig.load(config_path)
            self.assertEqual(api.register_calls[0][1], "one-time")
            self.assertEqual(saved.agent_token, "agent-token")
            self.assertEqual(saved.registration_token, "")
            self.assertEqual(load_json(data_dir / "status.json", {})["registration_state"], "registered")

    def test_status_snapshot_redacts_server_url_credentials_and_query(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(
                data_dir,
                server_url="https://user:secret@center.example.test/cc?token=hidden#fragment",
            )
            runtime = AgentRuntime(FakePlatform(data_dir), config_path)
            runtime._write_status({"hostname": "PC-01", "bases": [], "sessions": []})
            status = load_json(data_dir / "status.json", {})
            self.assertEqual(status["server_url"], "https://center.example.test/cc")
            self.assertNotIn("secret", json.dumps(status))
            self.assertNotIn("hidden", json.dumps(status))

    def test_event_outbox_retries_stable_ids_across_offline_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            runtime = AgentRuntime(FakePlatform(data_dir), config_path)
            runtime._queue_event(
                "refusal",
                dedupe_key="refusal:company:7:process:42:100",
                level="ERROR",
                result="failed",
                description="Termination was refused",
                company_id=7,
                company_name="Company 7",
                object_type="session",
                object_id="process:42:100",
            )
            offline_api = FakeApiClient(failure=AgentApiError("connection refused"))
            with patch("client_agent.core.runtime.AgentApiClient", return_value=offline_api):
                runtime.cycle(force_network=True)

            first_batch = offline_api.heartbeat_calls[0][3]
            first_event_id = first_batch[0]["event_id"]
            runtime._last_heartbeat = time.monotonic() - 10
            with patch("client_agent.core.runtime.AgentApiClient", return_value=offline_api):
                runtime.cycle(force_network=True)
            persisted = load_json(data_dir / "event-outbox.json", {})
            self.assertTrue(any(item["event"]["event_id"] == first_event_id for item in persisted["outbox"]))
            self.assertEqual(
                sum(item["event"]["event_type"] == "error" for item in persisted["outbox"]),
                1,
            )

            restarted = AgentRuntime(FakePlatform(data_dir), config_path)
            online_api = FakeApiClient()
            with patch("client_agent.core.runtime.AgentApiClient", return_value=online_api):
                restarted.cycle(force_network=True)

            retry_batch = online_api.heartbeat_calls[0][3]
            self.assertIn(first_event_id, [event["event_id"] for event in retry_batch])
            self.assertTrue(any(event["event_type"] == "error" for event in retry_batch))
            self.assertEqual(load_json(data_dir / "event-outbox.json", {})["outbox"], [])

    def test_event_batch_is_bounded_to_one_hundred_and_leaves_remainder_queued(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            runtime = AgentRuntime(FakePlatform(data_dir), config_path)
            for index in range(105):
                runtime._queue_event(
                    "error",
                    dedupe_key=f"test-error:{index}",
                    level="ERROR",
                    result="test",
                    description=f"test {index}",
                )
            api = FakeApiClient()
            with patch("client_agent.core.runtime.AgentApiClient", return_value=api):
                runtime.cycle(force_network=True)
            self.assertEqual(len(api.heartbeat_calls[0][3]), 100)
            self.assertEqual(len(load_json(data_dir / "event-outbox.json", {})["outbox"]), 5)

            runtime._last_heartbeat = time.monotonic() - 10
            next_api = FakeApiClient()
            with patch("client_agent.core.runtime.AgentApiClient", return_value=next_api):
                runtime.cycle(force_network=True)
            self.assertEqual(len(next_api.heartbeat_calls[0][3]), 5)
            self.assertEqual(load_json(data_dir / "event-outbox.json", {})["outbox"], [])

    def test_limit_and_refusal_events_do_not_repeat_each_monitor_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            session = {
                "session_id": "process:42:100",
                "process_id": 42,
                "base_id": "base-a",
                "user_name": "Ivan",
                "started_at": "2026-11-05T10:00:00+00:00",
            }
            platform = FakePlatform(data_dir, [session])
            platform.process_manager.termination_error = RuntimeError("access denied")
            runtime = AgentRuntime(platform, config_path)
            runtime._last_online = True
            runtime.policy = {"companies": [{
                "company_id": 7,
                "company_name": "Company 7",
                "mode": "enforce",
                "control_enabled": True,
                "limit_active": True,
                "limit": 0,
                "bases": [{"base_id": "base-a"}],
            }]}

            runtime._enforce([session])
            runtime._enforce([session])

            events = [item["event"] for item in load_json(data_dir / "event-outbox.json", {})["outbox"]]
            self.assertEqual(
                sum(event["event_type"] == "limit_reached" and event["object_type"] == "session" for event in events),
                1,
            )
            self.assertEqual(
                sum(event["event_type"] == "limit_reached" and event["object_type"] == "company" for event in events),
                1,
            )
            self.assertEqual([event["event_type"] for event in events].count("refusal"), 1)
            refusal_event = next(event for event in events if event["event_type"] == "refusal")
            self.assertEqual(refusal_event["object_id"], session["session_id"])
            for event in events:
                if hasattr(ComponentEvent, "model_validate"):
                    ComponentEvent.model_validate(event)
                else:
                    ComponentEvent.parse_obj(event)

    def test_local_collection_error_is_queued_and_sent_after_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            platform = FakePlatform(data_dir)
            platform.process_manager.refresh_error = RuntimeError("enumeration unavailable")
            runtime = AgentRuntime(platform, config_path)
            failed_api = FakeApiClient()
            with patch("client_agent.core.runtime.AgentApiClient", return_value=failed_api):
                runtime.cycle(force_network=True)
            self.assertEqual(failed_api.heartbeat_calls, [])
            self.assertEqual(len(load_json(data_dir / "event-outbox.json", {})["outbox"]), 1)

            platform.process_manager.refresh_error = None
            runtime._last_heartbeat = time.monotonic() - 10
            recovered_api = FakeApiClient()
            with patch("client_agent.core.runtime.AgentApiClient", return_value=recovered_api):
                runtime.cycle(force_network=True)
            self.assertEqual(recovered_api.heartbeat_calls[0][3][0]["event_type"], "error")
            self.assertEqual(load_json(data_dir / "event-outbox.json", {})["outbox"], [])

    def test_api_client_adds_events_at_heartbeat_top_level_and_caps_batch(self) -> None:
        client = AgentApiClient("https://center.example.test")
        events = [{"event_id": str(index)} for index in range(105)]
        with patch.object(client, "_post", return_value={"policy": {}}) as post:
            client.heartbeat("agent-1", "token", {"sessions": []}, events)
        payload = post.call_args.args[1]
        self.assertEqual(payload["sessions"], [])
        self.assertEqual(len(payload["events"]), 100)
        self.assertEqual(payload["events"][0]["event_id"], "0")

    def test_server_terminate_command_targets_only_the_matching_local_session(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            sessions = [
                {"session_id": "process:41", "process_id": 41, "base_id": "base-1"},
                {"session_id": "process:42", "process_id": 42, "base_id": "base-1"},
            ]
            platform = FakePlatform(data_dir, sessions)
            runtime = AgentRuntime(platform, config_path)
            api = FakeApiClient()

            runtime._execute_commands(api, [{
                "id": 7,
                "type": "terminate_session",
                "payload": {"session_id": "process:42", "base_id": "base-1", "reason": "Администратор подтвердил завершение"},
            }])

            self.assertEqual(platform.process_manager.terminated, [42])
            self.assertGreaterEqual(platform.process_manager.refresh_count, 1)
            self.assertEqual(api.acknowledgements[0][2:4], (7, True))
            self.assertIn("Администратор подтвердил завершение", api.acknowledgements[0][4])

            runtime._execute_commands(api, [{
                "id": 8,
                "type": "terminate_session",
                "payload": {"session_id": "process:42", "base_id": "other-base", "reason": "Wrong target"},
            }])
            self.assertEqual(platform.process_manager.terminated, [42])
            self.assertEqual(api.acknowledgements[1][2:4], (8, False))

    def test_terminate_command_ignores_stale_snapshot_when_live_target_changed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            platform = FakePlatform(data_dir, [{
                "session_id": "process:42",
                "process_id": 42,
                "base_id": "changed-base",
                "base_path": "C:/Changed",
            }])
            runtime = AgentRuntime(platform, config_path)
            runtime._last_snapshot["sessions"] = [{
                "session_id": "process:42",
                "process_id": 42,
                "base_id": "base-1",
                "base_path": "C:/Original",
            }]
            api = FakeApiClient()

            runtime._execute_commands(api, [{
                "id": 9,
                "type": "terminate_session",
                "payload": {"session_id": "process:42", "base_id": "base-1", "reason": "Targeted termination"},
            }])

            self.assertEqual(platform.process_manager.terminated, [])
            self.assertEqual(platform.process_manager.refresh_count, 1)
            self.assertEqual(api.acknowledgements[0][2:4], (9, False))

    def test_terminate_command_rejects_pid_reuse_on_same_base(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            platform = FakePlatform(data_dir, [{
                "session_id": "process:42:200000000",
                "process_id": 42,
                "base_id": "base-1",
                "process_start_time": 200.0,
            }])
            runtime = AgentRuntime(platform, config_path)
            runtime._last_snapshot["sessions"] = [{
                "session_id": "process:42:100000000",
                "process_id": 42,
                "base_id": "base-1",
                "process_start_time": 100.0,
            }]
            api = FakeApiClient()

            runtime._execute_commands(api, [{
                "id": 11,
                "type": "terminate_session",
                "payload": {
                    "session_id": "process:42:100000000",
                    "base_id": "base-1",
                    "reason": "Targeted termination",
                },
            }])

            self.assertEqual(platform.process_manager.terminated, [])
            self.assertEqual(platform.process_manager.refresh_count, 1)
            self.assertEqual(api.acknowledgements[0][2:4], (11, False))

    def test_terminate_command_negative_acks_if_fresh_collection_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            platform = FakePlatform(data_dir)
            platform.process_manager.refresh_error = RuntimeError("process enumeration failed")
            runtime = AgentRuntime(platform, config_path)
            runtime._last_snapshot["sessions"] = [{
                "session_id": "process:42",
                "process_id": 42,
                "base_id": "base-1",
            }]
            api = FakeApiClient()

            runtime._execute_commands(api, [{
                "id": 10,
                "type": "terminate_session",
                "payload": {"session_id": "process:42", "base_id": "base-1", "reason": "Targeted termination"},
            }])

            self.assertEqual(platform.process_manager.terminated, [])
            self.assertEqual(platform.process_manager.refresh_count, 1)
            self.assertEqual(api.acknowledgements[0][2:4], (10, False))

    def test_windows_termination_checks_live_executable_base_and_start_time(self) -> None:
        base_path = str((Path(tempfile.gettempdir()) / "1c-agent-test-base").resolve())
        base_id = hashlib.sha256(base_path.casefold().encode("utf-8")).hexdigest()[:32]
        expected = {
            "session_id": "process:42:100000000",
            "process_id": 42,
            "windows_session_id": None,
            "base_id": base_id,
            "base_path": base_path,
            "executable": "1cv8.exe",
            "process_start_time": 100.0,
        }

        class LiveProcess:
            def __init__(self, *, name: str = "1cv8.exe", started: float = 100.0) -> None:
                self.name_value = name
                self.started = started
                self.terminated = False

            def as_dict(self, attrs, ad_value=None):
                return {
                    "pid": 42,
                    "name": self.name_value,
                    "cmdline": [self.name_value, "/F", base_path],
                    "create_time": self.started,
                }

            def is_running(self) -> bool:
                return True

            def terminate(self) -> None:
                self.terminated = True

            def wait(self, timeout: float) -> None:
                return None

            def kill(self) -> None:
                self.terminated = True

        class PsutilError(Exception):
            pass

        class PsutilTimeout(Exception):
            pass

        first = LiveProcess()
        fake_psutil = SimpleNamespace(
            Process=lambda process_id: first,
            Error=PsutilError,
            TimeoutExpired=PsutilTimeout,
        )
        manager = WindowsProcessManager()
        with patch.dict(sys.modules, {"psutil": fake_psutil}):
            manager.terminate_process(42, expected)
        self.assertTrue(first.terminated)

        reused_pid = LiveProcess(started=101.0)
        fake_psutil.Process = lambda process_id: reused_pid
        with patch.dict(sys.modules, {"psutil": fake_psutil}):
            with self.assertRaises(RuntimeError):
                manager.terminate_process(42, expected)
        self.assertFalse(reused_pid.terminated)

        changed_executable = LiveProcess(name="notepad.exe")
        fake_psutil.Process = lambda process_id: changed_executable
        with patch.dict(sys.modules, {"psutil": fake_psutil}):
            with self.assertRaises(RuntimeError):
                manager.terminate_process(42, expected)
        self.assertFalse(changed_executable.terminated)

    def test_cached_company_policies_enforce_limits_only_for_assigned_base_ids(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            sessions = [
                {"session_id": "a-1", "process_id": 11, "base_id": "base-a", "user_name": "A1", "started_at": "1"},
                {"session_id": "a-2", "process_id": 12, "base_id": "base-a", "user_name": "A2", "started_at": "2"},
                {"session_id": "b-1", "process_id": 21, "base_id": "base-b", "user_name": "B1", "started_at": "1"},
                {"session_id": "b-2", "process_id": 22, "base_id": "base-b", "user_name": "B2", "started_at": "2"},
            ]
            policies = {
                "companies": [
                    {
                        "company_id": 1,
                        "company_name": "Компания A",
                        "mode": "restricting",
                        "control_enabled": True,
                        "limit_active": True,
                        "limit": 1,
                        "excluded_users": [],
                        "bases": [{"base_id": "base-a"}],
                    },
                    {
                        "company_id": 2,
                        "company_name": "Компания B",
                        "mode": "restricting",
                        "control_enabled": True,
                        "limit_active": True,
                        "limit": 2,
                        "excluded_users": [],
                        "bases": [{"base_id": "base-b"}],
                    },
                ]
            }
            platform = FakePlatform(data_dir, sessions)
            runtime = AgentRuntime(platform, config_path)
            api = FakeApiClient(policy=policies)

            with patch("client_agent.core.runtime.AgentApiClient", return_value=api):
                runtime.cycle(force_network=True)

            self.assertEqual(platform.process_manager.terminated, [12])
            cached_policy = load_json(data_dir / "policy.json", {})
            self.assertEqual(len(cached_policy["companies"]), 2)

            platform.process_manager.terminated.clear()
            runtime._last_heartbeat = time.monotonic() - 10
            offline_api = FakeApiClient(failure=AgentApiError("connection refused"))
            with patch("client_agent.core.runtime.AgentApiClient", return_value=offline_api):
                runtime.cycle(force_network=True)
            self.assertEqual(platform.process_manager.terminated, [12])
            self.assertEqual(load_json(data_dir / "status.json", {})["connection_state"], "OFFLINE")
            self.assertEqual(len(load_json(data_dir / "policy.json", {})["companies"]), 2)

    def test_active_zero_company_quota_denies_sessions_but_inactive_zero_is_unlimited(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            session = {
                "session_id": "process:42",
                "process_id": 42,
                "base_id": "base-zero-share",
                "user_name": "Иванов",
                "started_at": "2026-11-05T10:00:00+00:00",
            }
            platform = FakePlatform(data_dir, [session])
            runtime = AgentRuntime(platform, config_path)
            runtime._last_online = True
            runtime._last_snapshot = {"sessions": [session]}
            runtime.policy = {"companies": [{
                "company_id": 7,
                "company_name": "Zero-share company",
                "mode": "enforce",
                "control_enabled": True,
                "limit_active": True,
                "limit": 0,
                "bases": [{"base_id": "base-zero-share"}],
            }]}

            runtime._enforce([session])
            self.assertEqual(platform.process_manager.terminated, [42])
            self.assertTrue(runtime._policy_limit_reached())

            platform.process_manager.terminated.clear()
            runtime.policy["companies"][0]["control_enabled"] = False
            runtime.policy["companies"][0]["limit_active"] = False
            runtime._enforce([session])
            self.assertEqual(platform.process_manager.terminated, [])
            self.assertFalse(runtime._policy_limit_reached())

    def test_manual_sync_is_a_data_free_marker_consumed_once_by_service(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            request_service_sync(data_dir)
            self.assertTrue(consume_service_sync(data_dir))
            self.assertFalse(consume_service_sync(data_dir))

    def test_offline_company_policy_observes_monitor_and_denies_only_new_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            baseline = {
                "session_id": "process:41",
                "process_id": 41,
                "base_id": "base-1",
                "user_name": "Иванов",
                "started_at": "2026-11-01T09:00:00+00:00",
            }
            new_session = {
                "session_id": "process:42",
                "process_id": 42,
                "base_id": "base-1",
                "user_name": "Петров",
                "started_at": "2026-11-01T10:00:00+00:00",
            }
            platform = FakePlatform(data_dir)
            platform.process_manager.sessions = [baseline, new_session]
            runtime = AgentRuntime(platform, config_path)
            runtime.policy = {
                "companies": [{
                    "company_id": 1,
                    "company_name": "Компания A",
                    "mode": "enforce",
                    "control_enabled": True,
                    "limit_active": True,
                    "limit": 1,
                    "excluded_users": [],
                    "bases": [{"base_id": "base-1"}],
                }]
            }
            runtime._last_online = False
            runtime._last_online_sessions = [baseline]
            runtime._has_online_baseline = True

            runtime.policy["companies"][0]["offline_policy"] = "monitor"
            runtime._enforce([baseline, new_session])
            self.assertEqual(platform.process_manager.terminated, [])

            runtime.policy["companies"][0]["offline_policy"] = "reserve"
            runtime.policy["companies"][0]["reservation_seconds"] = 30
            runtime._last_sync = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
            runtime._enforce([baseline, new_session])
            self.assertEqual(platform.process_manager.terminated, [])

            runtime.policy["companies"][0]["offline_policy"] = "deny_new"
            runtime._enforce([baseline, new_session])
            self.assertEqual(platform.process_manager.terminated, [42])

    def test_successfully_denied_offline_session_emits_deduplicated_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            baseline = {
                "session_id": "process:41",
                "process_id": 41,
                "base_id": "base-1",
                "user_name": "Иванов",
                "started_at": "2026-11-01T09:00:00+00:00",
            }
            new_session = {
                "session_id": "process:42",
                "process_id": 42,
                "base_id": "base-1",
                "user_name": "Петров",
                "started_at": "2026-11-01T10:00:00+00:00",
            }
            platform = FakePlatform(data_dir, [baseline, new_session])
            runtime = AgentRuntime(platform, config_path)
            runtime.policy = {"companies": [{
                "company_id": 1,
                "company_name": "Компания A",
                "mode": "enforce",
                "control_enabled": True,
                "limit_active": True,
                "limit": 10,
                "offline_policy": "deny_new",
                "bases": [{"base_id": "base-1"}],
            }]}
            runtime._last_online = False
            runtime._last_online_sessions = [baseline]
            runtime._has_online_baseline = True

            runtime._enforce([baseline, new_session])
            runtime._enforce([baseline])

            self.assertEqual(platform.process_manager.terminated, [42])
            events = [item["event"] for item in load_json(data_dir / "event-outbox.json", {})["outbox"]]
            self.assertEqual([event["event_type"] for event in events].count("limit_reached"), 1)
            self.assertEqual([event["event_type"] for event in events].count("refusal"), 1)
            refusal_event = next(event for event in events if event["event_type"] == "refusal")
            self.assertEqual(refusal_event["object_id"], new_session["session_id"])
            self.assertEqual(refusal_event["result"], "denied")

    def test_company_quota_threshold_event_deduplicates_and_rearms_below_limit(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp) / "data"
            config_path = self._write_config(data_dir)
            sessions = [
                {
                    "session_id": f"process:{process_id}",
                    "process_id": process_id,
                    "base_id": "base-1",
                    "user_name": f"User {process_id}",
                    "started_at": f"2026-11-01T{hour:02d}:00:00+00:00",
                }
                for process_id, hour in ((41, 9), (42, 10))
            ]
            platform = FakePlatform(data_dir, sessions)
            runtime = AgentRuntime(platform, config_path)
            runtime.policy = {"companies": [{
                "company_id": 1,
                "company_name": "Компания A",
                "mode": "enforce",
                "control_enabled": True,
                "limit_active": True,
                "limit": 2,
                "bases": [{"base_id": "base-1"}],
            }]}
            runtime._last_online = True

            runtime._enforce(sessions)
            runtime._enforce(sessions)
            events = [item["event"] for item in load_json(data_dir / "event-outbox.json", {})["outbox"]]
            self.assertEqual([event["event_type"] for event in events].count("limit_reached"), 1)
            threshold = next(event for event in events if event["event_type"] == "limit_reached")
            self.assertEqual(threshold["object_type"], "company")
            self.assertEqual(threshold["result"], "threshold_reached")
            self.assertEqual(platform.process_manager.terminated, [])

            runtime._enforce(sessions[:1])
            runtime._enforce(sessions)
            events = [item["event"] for item in load_json(data_dir / "event-outbox.json", {})["outbox"]]
            self.assertEqual([event["event_type"] for event in events].count("limit_reached"), 2)

    def test_config_clamps_intervals_and_deduplicates_multiple_roots(self) -> None:
        config = AgentConfig(
            heartbeat_interval=1,
            monitor_interval_seconds=500,
            base_roots=["C:/Bases", "c:/bases", "D:/Bases"],
            auto_reconnect="false",
        )
        self.assertEqual(config.heartbeat_interval, 5)
        self.assertEqual(config.monitor_interval_seconds, 300)
        self.assertEqual(config.base_roots, ["C:/Bases", "D:/Bases"])
        self.assertFalse(config.auto_reconnect)


if __name__ == "__main__":
    unittest.main()
