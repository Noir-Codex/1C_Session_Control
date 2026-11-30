from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from server_node.runtime import ServerNodeRuntime
from server_node.storage import NodeConfig


def _snapshot(*session_ids: str) -> dict:
    return {
        "servers": [{
            "endpoint": "127.0.0.1:1545",
            "clusters": [{
                "cluster": {"id": "cluster-1"},
                "sessions": [
                    {
                        "id": session_id,
                        "infobase_id": "base-1",
                        "user_name": "user-" + session_id,
                        "app_id": "1cv8c",
                        "started_at": f"2026-11-05T00:00:{index:02d}+00:00",
                    }
                    for index, session_id in enumerate(session_ids)
                ],
            }],
        }],
    }


def _policy(**overrides) -> dict:
    return {
        "company_id": 7,
        "company_name": "Finance",
        "mode": "enforce",
        "control_enabled": True,
        "limit_active": True,
        "limit": 1,
        "excluded_users": [],
        "offline_policy": "last_policy",
        "reservation_seconds": 300,
        "bases": [{
            "endpoint": "127.0.0.1:1545",
            "cluster_id": "cluster-1",
            "infobase_id": "base-1",
        }],
        **overrides,
    }


class ServerNodePolicyTests(unittest.TestCase):
    def _runtime(self, directory: str) -> ServerNodeRuntime:
        return ServerNodeRuntime(Path(directory) / "node.json", Path(directory))

    def _capture_terminations(self, runtime: ServerNodeRuntime) -> list[tuple[str, ...]]:
        calls: list[tuple[str, ...]] = []
        runtime._terminate = lambda endpoint, cluster, session, reason: calls.append(
            (endpoint, cluster, session, reason)
        ) or "terminated"
        return calls

    def test_cycle_applies_policy_received_in_the_heartbeat(self) -> None:
        class FakeApiClient:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def heartbeat(self, _node_id, _token, _payload, *, events=None):
                return {"policy": {"companies": [_policy()]}}

        with tempfile.TemporaryDirectory() as directory:
            config = NodeConfig(node_id="node-1", node_token="node-token", center_url="https://cc")
            with patch("server_node.runtime.NodeConfig.load", return_value=config):
                runtime = ServerNodeRuntime(
                    Path(directory) / "node.json",
                    Path(directory),
                    snapshot_provider=lambda: {"last_updated": "now", **_snapshot("old", "new")},
                )
            calls = self._capture_terminations(runtime)
            with patch("server_node.runtime.NodeApiClient", FakeApiClient):
                runtime.cycle()

            self.assertEqual([call[2] for call in calls], ["new"])
            self.assertTrue((Path(directory) / "last_connected_snapshot.json").is_file())

    def test_offline_last_policy_continues_to_enforce_cached_allowance(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            runtime.policy = {"companies": [_policy(offline_policy="last_policy")]}
            calls = self._capture_terminations(runtime)

            runtime._enforce(
                _snapshot("old", "new"), online=False,
                last_sync="2020-01-01T00:00:00+00:00", baseline_snapshot=None,
            )

            self.assertEqual([call[2] for call in calls], ["new"])

    def test_reservation_expires_from_last_successful_sync(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            runtime.policy = {"companies": [_policy(offline_policy="reserve", reservation_seconds=30)]}
            calls = self._capture_terminations(runtime)
            recent_sync = datetime.now(timezone.utc).isoformat()

            runtime._enforce(_snapshot("old", "new"), online=False, last_sync=recent_sync)
            self.assertEqual([call[2] for call in calls], ["new"])

            calls.clear()
            expired_sync = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
            runtime._enforce(_snapshot("old", "new"), online=False, last_sync=expired_sync)
            self.assertEqual(calls, [])

    def test_monitor_policy_is_observe_only_online_and_offline(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            calls = self._capture_terminations(runtime)
            runtime.policy = {"companies": [_policy(mode="monitor", offline_policy="last_policy")]}

            runtime._enforce(_snapshot("old", "new"), online=True, last_sync=None)
            runtime.policy = {"companies": [_policy(offline_policy="monitor")]}
            runtime._enforce(_snapshot("old", "new"), online=False, last_sync=None)

            self.assertEqual(calls, [])

    def test_deny_new_terminates_only_sessions_absent_from_connected_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            runtime.policy = {"companies": [_policy(offline_policy="deny_new")]}
            calls = self._capture_terminations(runtime)

            runtime._enforce(
                _snapshot("old", "new"), online=False, last_sync=None,
                baseline_snapshot=_snapshot("old"),
            )

            self.assertEqual([call[2] for call in calls], ["new"])
            self.assertIn("автономном режиме", calls[0][3])


if __name__ == "__main__":
    unittest.main()
