from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException

from control_center.agents.store import AgentStore
from control_center.api.agents import heartbeat as agent_heartbeat
from control_center.api.nodes import heartbeat as node_heartbeat
from control_center.application import _watch_component_states
from control_center.events import EventStore
from control_center.monitor import DistributedMonitor
from control_center.nodes.store import NodeStore
from shared.company_store import AssignedInfobase, CompanyStore


class HeartbeatRequest:
    def __init__(self, app: SimpleNamespace, token: str, payload: dict) -> None:
        self.app = app
        self.headers = {"authorization": f"Bearer {token}"}
        self.client = SimpleNamespace(host="127.0.0.9")
        self._payload = payload

    async def json(self) -> dict:
        return dict(self._payload)


class ComponentViews:
    def __init__(self, values: list[dict]) -> None:
        self.values = values

    def list_nodes(self) -> list[dict]:
        return list(self.values)

    def list_agents(self) -> list[dict]:
        return list(self.values)


class ControlCenterComponentEventTests(unittest.TestCase):
    def test_node_event_batch_is_validated_before_snapshot_mutation_and_deduplicated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "events.db"
            nodes = NodeStore(database)
            agents = AgentStore(database)
            companies = CompanyStore(database)
            events = EventStore(database)
            node_id, token = nodes.register({"node_id": "node-authenticated", "hostname": "server"})
            company_id = companies.create_company(
                "Server company",
                bases=(AssignedInfobase(
                    server_endpoint=f"{node_id}::ras:1545",
                    cluster_id="cluster-1",
                    infobase_id="base-1",
                    infobase_name="Production",
                    source_type="server_node",
                    source_id=node_id,
                ),),
            )
            monitor = SimpleNamespace(
                policies_for_node=lambda _node_id: [],
                user_session_count=lambda _company: 0,
            )
            app = SimpleNamespace(state=SimpleNamespace(
                nodes=nodes, agents=agents, companies=companies, events=events, monitor=monitor,
            ))

            invalid = HeartbeatRequest(app, token, {
                "snapshot": {"servers": []},
                "events": [{"event_id": "broken", "event_type": "session_started", "occurred_at": "bad"}],
            })
            with self.assertRaises(HTTPException) as rejected:
                asyncio.run(node_heartbeat(invalid, node_id))
            self.assertEqual(rejected.exception.status_code, 400)
            self.assertEqual(nodes.get_node(node_id)["snapshot"], {})
            self.assertEqual(nodes.get_node(node_id)["last_heartbeat_at"], "")

            event = {
                "event_id": "component-event-1",
                "event_type": "limit_reached",
                "occurred_at": "2026-11-05T10:00:00Z",
                "level": "WARNING",
                "description": "Limit reached",
            }
            snapshot = {"servers": [{
                "server_name": "RAS",
                "endpoint": "ras:1545",
                "clusters": [{
                    "cluster": {"id": "cluster-1"},
                    "infobases": [{"id": "base-1", "name": "Production"}],
                    "sessions": [{
                        "id": "session-1", "infobase_id": "base-1", "user_name": "Пользователь",
                        "app_id": "1cv8c", "started_at": "2026-11-05T09:00:00Z",
                    }],
                }],
            }], "errors": []}
            payload = {
                "source_type": "client_agent",
                "source_id": "spoofed-source",
                "snapshot": snapshot,
                "events": [event],
            }
            asyncio.run(node_heartbeat(HeartbeatRequest(app, token, payload), node_id))
            asyncio.run(node_heartbeat(HeartbeatRequest(app, token, payload), node_id))

            degraded = {"snapshot": {"servers": [{
                **snapshot["servers"][0],
                "clusters": [{**snapshot["servers"][0]["clusters"][0], "sessions": []}],
            }], "errors": []}, "error": "local collection failed"}
            asyncio.run(node_heartbeat(HeartbeatRequest(app, token, degraded), node_id))
            empty_good = {"snapshot": {"servers": [{
                **snapshot["servers"][0],
                "clusters": [{**snapshot["servers"][0]["clusters"][0], "sessions": []}],
            }], "errors": []}}
            asyncio.run(node_heartbeat(HeartbeatRequest(app, token, empty_good), node_id))
            asyncio.run(node_heartbeat(HeartbeatRequest(app, token, empty_good), node_id))

            rows = [row for row in events.list_events(limit=100) if row["event_id"] == "component-event-1"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["source_type"], "server_node")
            self.assertEqual(rows[0]["source_id"], node_id)
            self.assertEqual(rows[0]["source_name"], "server")
            session_rows = [row for row in events.list_events(limit=100) if row["event_type"] in {"session_started", "session_ended"}]
            self.assertEqual([row["event_type"] for row in session_rows].count("session_started"), 1)
            self.assertEqual([row["event_type"] for row in session_rows].count("session_ended"), 1)
            self.assertTrue(all(row["company_id"] == str(company_id) for row in session_rows))
            self.assertTrue(all(row["source_id"] == node_id and row["base_id"] == "base-1" for row in session_rows))

    def test_agent_session_deltas_ignore_degraded_snapshots_and_keep_context(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "events.db"
            agents = AgentStore(database)
            nodes = NodeStore(database)
            companies = CompanyStore(database)
            events = EventStore(database)
            agent_id, token = agents.register({
                "agent_id": "agent-1", "name": "Workstation", "hostname": "pc-1"
            })
            company_id = companies.create_company(
                "Finance",
                session_limit=1,
                mode="enforce",
                bases=(AssignedInfobase(
                    server_endpoint=f"agent::{agent_id}",
                    cluster_id="",
                    infobase_id="file-base",
                    infobase_name="Finance file",
                    source_type="client_agent",
                    source_id=agent_id,
                    base_path="C:/1C/Finance",
                ),),
            )
            monitor = DistributedMonitor(nodes, companies, agents)
            app = SimpleNamespace(state=SimpleNamespace(
                agents=agents, nodes=nodes, companies=companies, events=events, monitor=monitor,
            ))

            good = {
                "source_id": "spoofed-agent",
                "bases": [{"base_id": "file-base", "name": "Finance file", "path": "C:/1C/Finance"}],
                "sessions": [{
                    "session_id": "process:42", "base_id": "file-base", "base_name": "Finance file",
                    "user_name": "Иван", "application": "1cv8c", "started_at": "2026-11-05T09:00:00Z",
                }],
                "events": [{
                    "event_id": "agent-event-1", "event_type": "refusal",
                    "occurred_at": "2026-11-05T10:05:00Z", "level": "WARNING",
                    "description": "Refusal",
                }],
            }
            asyncio.run(agent_heartbeat(HeartbeatRequest(app, token, good), agent_id))
            asyncio.run(agent_heartbeat(HeartbeatRequest(app, token, good), agent_id))
            degraded = {**good, "sessions": [], "error": "local collection failed"}
            asyncio.run(agent_heartbeat(HeartbeatRequest(app, token, degraded), agent_id))

            before_end = events.list_events(limit=100)
            starts = [row for row in before_end if row["event_type"] == "session_started"]
            ends = [row for row in before_end if row["event_type"] == "session_ended"]
            self.assertEqual(len(starts), 1)
            self.assertEqual(ends, [])
            self.assertEqual(starts[0]["company_id"], str(company_id))
            self.assertEqual(starts[0]["company_name"], "Finance")
            self.assertEqual(starts[0]["source_id"], agent_id)
            self.assertEqual(starts[0]["base_id"], "file-base")
            self.assertEqual(starts[0]["user_name"], "Иван")
            component_rows = [row for row in before_end if row["event_id"] == "agent-event-1"]
            self.assertEqual(len(component_rows), 1)
            self.assertEqual(component_rows[0]["source_type"], "client_agent")
            self.assertEqual(component_rows[0]["source_id"], agent_id)

            empty_good = {"bases": good["bases"], "sessions": []}
            asyncio.run(agent_heartbeat(HeartbeatRequest(app, token, empty_good), agent_id))
            asyncio.run(agent_heartbeat(HeartbeatRequest(app, token, empty_good), agent_id))
            rows = events.list_events(limit=100)
            ends = [row for row in rows if row["event_type"] == "session_ended"]
            self.assertEqual(len(ends), 1)
            self.assertEqual(ends[0]["company_id"], str(company_id))
            self.assertEqual(ends[0]["base_id"], "file-base")
            self.assertEqual(ends[0]["object_id"], "process:42")
            limit_events = [row for row in rows if row["event_type"] == "limit_reached"]
            self.assertEqual(len(limit_events), 1)
            self.assertEqual(limit_events[0]["company_id"], str(company_id))

            asyncio.run(agent_heartbeat(HeartbeatRequest(app, token, good), agent_id))
            limit_events = [
                row for row in events.list_events(limit=100) if row["event_type"] == "limit_reached"
            ]
            self.assertEqual(len(limit_events), 2)

    def test_state_watcher_records_offline_and_reconnect_once_across_store_restart(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "events.db"
            store = EventStore(database)
            components_online = (
                [{"id": "node-1", "name": "Server 1", "state": "ONLINE"}],
                [{"id": "agent-1", "name": "PC 1", "state": "ONLINE"}],
            )
            self.assertEqual(store.sync_component_states(*components_online), 0)

            store = EventStore(database)
            components_offline = (
                [{"id": "node-1", "name": "Server 1", "state": "OFFLINE"}],
                [{"id": "agent-1", "name": "PC 1", "state": "OFFLINE"}],
            )
            self.assertEqual(store.sync_component_states(*components_offline), 2)
            self.assertEqual(store.sync_component_states(*components_offline), 0)

            store = EventStore(database)
            self.assertEqual(store.sync_component_states(*components_offline), 0)
            self.assertEqual(store.sync_component_states(*components_online), 2)
            self.assertEqual(store.sync_component_states(*components_online), 0)

            rows = store.list_events(limit=100)
            self.assertEqual(sum(row["event_type"] == "offline" for row in rows), 2)
            self.assertEqual(sum(row["event_type"] == "reconnect" for row in rows), 2)
            self.assertEqual({row["source_type"] for row in rows}, {"server_node", "client_agent"})

    def test_background_state_watcher_runs_without_ui_requests(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            events = EventStore(Path(directory) / "events.db")
            views = ComponentViews([{"id": "node-1", "name": "Server 1", "state": "ONLINE"}])
            company = SimpleNamespace(
                id=7, name="Operations", mode="enforce", enforcement_enabled=True, session_limit=1,
            )
            usage = {"count": 1}
            application = SimpleNamespace(state=SimpleNamespace(
                nodes=views,
                agents=SimpleNamespace(list_agents=lambda: []),
                events=events,
                companies=SimpleNamespace(list_companies=lambda: [company]),
                monitor=SimpleNamespace(user_session_count=lambda _company: usage["count"]),
            ))
            events.sync_company_limit_states([{
                "company_id": 7, "company_name": "Operations", "mode": "enforce",
                "session_limit": 1, "session_count": 1,
            }])

            async def run_watcher() -> None:
                watcher = asyncio.create_task(_watch_component_states(application, 0.01))
                await asyncio.sleep(0.08)
                usage["count"] = 0
                views.values[0]["state"] = "OFFLINE"
                await asyncio.sleep(0.08)
                usage["count"] = 1
                views.values[0]["state"] = "ONLINE"
                await asyncio.sleep(0.08)
                watcher.cancel()
                try:
                    await watcher
                except asyncio.CancelledError:
                    pass

            asyncio.run(run_watcher())
            rows = [row for row in events.list_events(limit=100) if row["event_type"] == "offline"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["source_id"], "node-1")
            self.assertEqual(
                sum(row["event_type"] == "reconnect" for row in events.list_events(limit=100)), 1
            )
            self.assertEqual(
                sum(row["event_type"] == "limit_reached" for row in events.list_events(limit=100)), 2
            )

    def test_company_limit_events_are_deduplicated_per_crossing_and_reset_below_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "events.db"
            store = EventStore(database)

            def update(count: int, *, mode: str = "enforce", limit: int = 4) -> int:
                return store.sync_company_limit_states([{
                    "company_id": 12,
                    "company_name": "Operations",
                    "mode": mode,
                    "session_limit": limit,
                    "session_count": count,
                }])

            self.assertEqual(update(3), 0)
            self.assertEqual(update(4), 1)
            self.assertEqual(update(5), 0)
            self.assertEqual(EventStore(database).sync_company_limit_states([{
                "company_id": 12, "company_name": "Operations", "mode": "enforce",
                "session_limit": 4, "session_count": 5,
            }]), 0)
            self.assertEqual(update(2), 0)
            self.assertEqual(update(4), 1)
            self.assertEqual(update(5, mode="warn"), 0)
            self.assertEqual(update(4, mode="monitor", limit=0), 0)

            rows = [row for row in store.list_events(limit=100) if row["event_type"] == "limit_reached"]
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(row["source_type"] == "company" for row in rows))
            self.assertTrue(all(row["company_id"] == "12" for row in rows))


if __name__ == "__main__":
    unittest.main()
