from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from server_node.communication import NodeApiClient
from server_node.monitor import MonitorService
from server_node.runtime import ServerNodeRuntime
from server_node.storage import NodeConfig, NodeEventOutbox
from shared.auth import ClusterCredentials
from shared.company_store import AssignedInfobase, Company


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
                        "user_name": f"user-{session_id}",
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
        "offline_policy": "last_policy",
        "bases": [{
            "endpoint": "127.0.0.1:1545",
            "cluster_id": "cluster-1",
            "infobase_id": "base-1",
        }],
        **overrides,
    }


class ServerNodeEventOutboxTests(unittest.TestCase):
    def _event(self, object_id: str = "session-1") -> dict:
        return {
            "event_type": "error",
            "level": "ERROR",
            "object_type": "ras_collection",
            "object_id": object_id,
            "result": "failed",
            "description": "RAS недоступен",
        }

    def test_pending_events_survive_restart_with_stable_ids_until_acknowledged(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "event_outbox.json"
            first = NodeEventOutbox(path)
            first_id = first.append(self._event())
            self.assertIsNotNone(first_id)

            restarted = NodeEventOutbox(path)
            pending = restarted.pending()
            self.assertEqual([item["event_id"] for item in pending], [first_id])
            self.assertEqual(pending[0]["event_type"], "error")

            restarted.acknowledge(["some-other-event"])
            self.assertEqual(restarted.pending()[0]["event_id"], first_id)
            restarted.acknowledge([str(first_id)])
            self.assertEqual(restarted.pending(), [])

    def test_active_condition_is_deduplicated_across_ack_and_restart_until_resolved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "event_outbox.json"
            first = NodeEventOutbox(path)
            fingerprint = NodeEventOutbox.fingerprint("collection.errors", "ras-1:timeout")
            first.update_active("collection.errors", {fingerprint: self._event()})
            event_id = first.pending()[0]["event_id"]
            first.acknowledge([event_id])

            restarted = NodeEventOutbox(path)
            restarted.update_active("collection.errors", {fingerprint: self._event()})
            self.assertEqual(restarted.pending(), [])

            restarted.update_active("collection.errors", {})
            restarted.update_active("collection.errors", {fingerprint: self._event()})
            self.assertEqual(len(restarted.pending()), 1)
            self.assertNotEqual(restarted.pending()[0]["event_id"], event_id)

    def test_batches_are_limited_to_100_and_queue_capacity_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            outbox = NodeEventOutbox(Path(directory) / "event_outbox.json")
            for index in range(101):
                self.assertIsNotNone(outbox.append(self._event(str(index))))
            self.assertEqual(len(outbox.pending(500)), 100)

            with patch.object(NodeEventOutbox, "MAX_PENDING_EVENTS", 1):
                bounded = NodeEventOutbox(Path(directory) / "bounded.json")
                self.assertIsNotNone(bounded.append(self._event("kept")))
                self.assertIsNone(bounded.append(self._event("dropped")))
                self.assertEqual([item["object_id"] for item in bounded.pending()], ["kept"])

    def test_heartbeat_wire_payload_carries_the_optional_event_batch(self) -> None:
        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            @staticmethod
            def read():
                return b'{"policy":{}}'

        client = NodeApiClient("https://control.example")
        events = [{"event_id": "event-1", "event_type": "error"}]
        with patch("urllib.request.urlopen", return_value=Response()) as open_url:
            self.assertEqual(client.heartbeat("node-1", "token", {"snapshot": {}}, events=events), {"policy": {}})

        request = open_url.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["events"], events)


class ServerNodeRuntimeEventTests(unittest.TestCase):
    def _runtime(self, directory: Path, *, snapshot_provider=None, outbox=None) -> ServerNodeRuntime:
        config = NodeConfig(
            node_id="node-1",
            node_token="node-token",
            center_url="https://control.example",
            cluster_password="cluster-secret",
        )
        with patch("server_node.runtime.NodeConfig.load", return_value=config):
            runtime = ServerNodeRuntime(
                directory / "node.json",
                directory,
                snapshot_provider=snapshot_provider or (lambda: {"last_updated": "now", **_snapshot()}),
                event_outbox=outbox,
            )
        return runtime

    def test_heartbeat_success_acknowledges_only_the_sent_batch(self) -> None:
        class FakeApiClient:
            received = None

            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def heartbeat(self, _node_id, _token, _payload, *, events=None):
                FakeApiClient.received = list(events or [])
                outbox.append({"event_type": "error", "object_id": "arrived-during-request"})
                return {}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outbox = NodeEventOutbox(root / "event_outbox.json")
            event_id = outbox.append({"event_type": "error", "description": "RAS timeout"})
            runtime = self._runtime(root, outbox=outbox)
            with patch("server_node.runtime.NodeApiClient", FakeApiClient):
                runtime.cycle()

            self.assertEqual([item["event_id"] for item in FakeApiClient.received], [event_id])
            self.assertEqual([item["object_id"] for item in outbox.pending()], ["arrived-during-request"])

    def test_failed_heartbeat_retains_event_and_retry_keeps_same_id(self) -> None:
        class FailingApiClient:
            received = None

            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def heartbeat(self, _node_id, _token, _payload, *, events=None):
                FailingApiClient.received = list(events or [])
                from server_node.communication import NodeApiError

                raise NodeApiError("offline")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outbox = NodeEventOutbox(root / "event_outbox.json")
            event_id = outbox.append({"event_type": "error", "description": "RAS timeout"})
            runtime = self._runtime(root, outbox=outbox)
            with patch("server_node.runtime.NodeApiClient", FailingApiClient):
                runtime.cycle()

            self.assertEqual(FailingApiClient.received[0]["event_id"], event_id)
            self.assertEqual(outbox.pending()[0]["event_id"], event_id)

    def test_collection_error_is_redacted_and_reported(self) -> None:
        class CapturingApiClient:
            received = None

            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def heartbeat(self, _node_id, _token, _payload, *, events=None):
                CapturingApiClient.received = list(events or [])
                return {}

        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(
                Path(directory),
                snapshot_provider=lambda: (_ for _ in ()).throw(RuntimeError("RAS failed: cluster-secret")),
            )
            with patch("server_node.runtime.NodeApiClient", CapturingApiClient):
                runtime.cycle()

            self.assertEqual(len(CapturingApiClient.received), 1)
            event = CapturingApiClient.received[0]
            self.assertEqual(event["event_type"], "error")
            self.assertNotIn("cluster-secret", event["description"])
            self.assertIn("[redacted]", event["description"])

    def test_distributed_limit_and_refusal_are_deduplicated_per_active_policy_and_session(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outbox = NodeEventOutbox(root / "event_outbox.json")
            runtime = self._runtime(root, outbox=outbox)
            runtime.policy = {"companies": [_policy()]}

            def fail_termination(*_args):
                raise RuntimeError("RAC termination failed")

            runtime._terminate = fail_termination
            for _ in range(2):
                runtime._enforce(_snapshot("old", "new"), online=True, last_sync=None)
            pending = outbox.pending()
            self.assertEqual([item["event_type"] for item in pending], ["limit_reached", "refusal"])
            outbox.acknowledge([item["event_id"] for item in pending])
            runtime._enforce(_snapshot("old", "new"), online=True, last_sync=None)
            self.assertEqual(outbox.pending(), [])

            runtime._enforce(_snapshot(), online=True, last_sync=None)
            runtime._enforce(_snapshot("old", "new"), online=True, last_sync=None)
            self.assertEqual([item["event_type"] for item in outbox.pending()], ["limit_reached", "refusal"])

    def test_limit_reached_reports_threshold_without_an_excess_session_and_resets_below_cap(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outbox = NodeEventOutbox(root / "event_outbox.json")
            runtime = self._runtime(root, outbox=outbox)
            runtime.policy = {"companies": [_policy()]}
            terminated = []
            runtime._terminate = lambda *args: terminated.append(args)

            runtime._enforce(_snapshot("only"), online=True, last_sync=None)
            pending = outbox.pending()
            self.assertEqual([item["event_type"] for item in pending], ["limit_reached"])
            self.assertEqual(terminated, [])
            event_id = pending[0]["event_id"]
            outbox.acknowledge([event_id])

            runtime._enforce(_snapshot("only"), online=True, last_sync=None)
            self.assertEqual(outbox.pending(), [])
            runtime._enforce(_snapshot(), online=True, last_sync=None)
            runtime._enforce(_snapshot("only"), online=True, last_sync=None)
            self.assertEqual([item["event_type"] for item in outbox.pending()], ["limit_reached"])
            self.assertNotEqual(outbox.pending()[0]["event_id"], event_id)

    def test_offline_deny_new_reports_refusal_after_successful_rac_termination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            outbox = NodeEventOutbox(root / "event_outbox.json")
            runtime = self._runtime(root, outbox=outbox)
            runtime.policy = {"companies": [_policy(offline_policy="deny_new")]}
            terminated = []
            runtime._terminate = lambda *args: terminated.append(args) or "terminated"

            runtime._enforce(
                _snapshot("old", "new"),
                online=False,
                last_sync=None,
                baseline_snapshot=_snapshot("old"),
            )

            self.assertEqual([item[2] for item in terminated], ["new"])
            refusal = next(item for item in outbox.pending() if item["event_type"] == "refusal")
            self.assertEqual(refusal["result"], "blocked")


class ServerNodeLocalPolicyEventTests(unittest.TestCase):
    def test_local_limit_reached_is_reported_at_exact_capacity(self) -> None:
        class Companies:
            def list_companies(self):
                return (Company(
                    id=3,
                    name="Local Finance",
                    session_limit=1,
                    bases=(AssignedInfobase("127.0.0.1:1545", "cluster-1", "base-1", "База"),),
                    enforcement_enabled=True,
                ),)

        class Rac:
            def terminate_session(self, *_args):
                raise AssertionError("no session exceeds the limit")

        with tempfile.TemporaryDirectory() as directory:
            outbox = NodeEventOutbox(Path(directory) / "event_outbox.json")
            monitor = MonitorService(Rac(), (), Companies(), event_reporter=outbox.update_active)
            credentials = ClusterCredentials("admin", "secret")
            one_session = _snapshot("only")["servers"]
            monitor._enforce(one_session, credentials)

            pending = outbox.pending()
            self.assertEqual([item["event_type"] for item in pending], ["limit_reached"])
            event_id = pending[0]["event_id"]
            outbox.acknowledge([event_id])
            monitor._enforce(one_session, credentials)
            self.assertEqual(outbox.pending(), [])
            monitor._enforce(_snapshot()["servers"], credentials)
            monitor._enforce(one_session, credentials)
            self.assertNotEqual(outbox.pending()[0]["event_id"], event_id)

    def test_local_quota_breach_and_rac_refusal_are_reported_without_poll_spam(self) -> None:
        class Companies:
            def list_companies(self):
                return (Company(
                    id=3,
                    name="Local Finance",
                    session_limit=1,
                    bases=(AssignedInfobase("127.0.0.1:1545", "cluster-1", "base-1", "База"),),
                    enforcement_enabled=True,
                ),)

        class FailingRac:
            def terminate_session(self, *_args):
                raise RuntimeError("RAC denied termination")

        with tempfile.TemporaryDirectory() as directory:
            outbox = NodeEventOutbox(Path(directory) / "event_outbox.json")
            monitor = MonitorService(
                FailingRac(),
                (),
                Companies(),
                event_reporter=outbox.update_active,
                active_event_provider=outbox.active_fingerprints,
            )
            snapshots = _snapshot("old", "new")["servers"]
            monitor._enforce(snapshots, ClusterCredentials("cluster-admin", "secret"))

            pending = outbox.pending()
            self.assertEqual([item["event_type"] for item in pending], ["limit_reached", "refusal"])
            outbox.acknowledge([item["event_id"] for item in pending])

            # A retry attempt is throttled locally; the unresolved refusal remains
            # active in the durable outbox state and is not reported again.
            monitor._enforce(snapshots, ClusterCredentials("cluster-admin", "secret"))
            self.assertEqual(outbox.pending(), [])


if __name__ == "__main__":
    unittest.main()
