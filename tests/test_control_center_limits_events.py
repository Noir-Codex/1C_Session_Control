from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

from control_center.events import EventStore, EventStoreError
from control_center.ui.routes import update_company_limits
from shared.auth import ClusterCredentials, CredentialStore
from shared.company_store import CompanyStore


class FormRequest:
    def __init__(self, app: SimpleNamespace, *, cookie_name: str, token: str, fields: dict[str, object]) -> None:
        self.app = app
        self.cookies = {cookie_name: token}
        self.headers = {"content-type": "application/x-www-form-urlencoded"}
        self._body = urlencode(fields, doseq=True).encode("utf-8")

    async def body(self) -> bytes:
        return self._body


class ControlCenterLimitsAndEventsTests(unittest.TestCase):
    def test_limits_route_updates_central_policy_and_rejects_invalid_mode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "control-center.db"
            companies = CompanyStore(database)
            company_id = companies.create_company(
                "Operations", description="Production company", session_limit=4
            )
            events = EventStore(database)
            credentials = CredentialStore()
            token = credentials.create(ClusterCredentials("admin", "secret"))
            app = SimpleNamespace(state=SimpleNamespace(
                companies=companies,
                events=events,
                credentials=credentials,
                auth_cookie_name="control-center-auth",
            ))

            request = FormRequest(app, cookie_name="control-center-auth", token=token, fields={
                "session_limit": "12",
                "mode": "enforce",
                "offline_policy": "reserve",
                "reservation_seconds": "900",
                "excluded_users": "service\nrobot",
            })
            response = asyncio.run(update_company_limits(request, str(company_id)))
            self.assertEqual(response.status_code, 303)
            company = companies.list_companies()[0]
            self.assertEqual(company.session_limit, 12)
            self.assertEqual(company.mode, "enforce")
            self.assertTrue(company.enforcement_enabled)
            self.assertEqual(company.offline_policy, "reserve")
            self.assertEqual(company.reservation_seconds, 900)
            self.assertEqual(company.excluded_users, ("service", "robot"))
            saved_events = events.list_events({"event_type": "limit_policy_changed", "user_name": "admin"})
            self.assertEqual(len(saved_events), 1)
            self.assertEqual(saved_events[0]["company_id"], str(company_id))

            invalid = FormRequest(app, cookie_name="control-center-auth", token=token, fields={
                "session_limit": "1",
                "mode": "unrestricted",
                "offline_policy": "reserve",
                "reservation_seconds": "120",
            })
            rejected = asyncio.run(update_company_limits(invalid, str(company_id)))
            self.assertEqual(rejected.status_code, 303)
            self.assertIn("error=", rejected.headers["location"])
            unchanged = companies.list_companies()[0]
            self.assertEqual(unchanged.session_limit, 12)
            self.assertEqual(unchanged.mode, "enforce")
            self.assertEqual(unchanged.reservation_seconds, 900)

    def test_event_journal_filters_by_date_company_source_type_and_user(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = EventStore(Path(directory) / "events.db")
            store.record(
                "registration",
                level="WARNING",
                occurred_at=datetime(2026, 11, 5, 12, 0, tzinfo=timezone.utc),
                company_id=7,
                company_name="Operations",
                source_type="client_agent",
                source_id="agent-1",
                source_name="Workstation 1",
                user_name="administrator",
                result="accepted",
                description="Agent joined",
            )
            store.record(
                "heartbeat",
                level="INFO",
                occurred_at=datetime(2026, 11, 5, 13, 0, tzinfo=timezone.utc),
                company_id=7,
                company_name="Operations",
                source_type="server_node",
                source_id="node-1",
                source_name="Server 1",
                user_name="administrator",
                result="received",
            )
            store.record(
                "registration",
                level="WARNING",
                occurred_at=datetime(2026, 11, 4, 12, 0, tzinfo=timezone.utc),
                company_id=7,
                company_name="Operations",
                source_type="client_agent",
                source_id="agent-1",
                user_name="administrator",
                result="accepted",
            )

            rows = store.list_events({
                "date_from": "2026-11-05",
                "date_to": "2026-11-05",
                "company_id": "7",
                "source_type": "client_agent",
                "source_id": "agent-1",
                "event_type": "registration",
                "level": "WARNING",
                "user_name": "admin",
            })
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["source_name"], "Workstation 1")
            self.assertEqual(rows[0]["description"], "Agent joined")
            self.assertEqual(store.filter_options()["companies"], [{"id": "7", "name": "Operations"}])

            with self.assertRaises(EventStoreError):
                store.list_events({"date_from": "not-a-date"})


class ControlCenterSourceAwareCompanyTests(unittest.TestCase):
    def test_company_creation_binds_bases_from_node_and_agent(self) -> None:
        from control_center.agents.store import AgentStore
        from control_center.monitor import DistributedMonitor
        from control_center.nodes.store import NodeStore
        from shared.ui.routes import base_key, create_company

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "control-center.db"
            companies = CompanyStore(database)
            nodes = NodeStore(database)
            agents = AgentStore(database)
            node_id, _node_token = nodes.register({
                "node_id": "node-source", "name": "Server 01", "hostname": "server-host"
            })
            nodes.heartbeat(node_id, {"snapshot": {"servers": [{
                "server_name": "RAS",
                "endpoint": "127.0.0.1:1545",
                "clusters": [{
                    "cluster": {"id": "cluster-1", "name": "Production"},
                    "infobases": [{"id": "server-base", "name": "Server Base"}],
                    "sessions": [],
                }],
            }]}}, "127.0.0.1")
            agent_id, _agent_token = agents.register({
                "agent_id": "agent-source", "name": "PC 01", "hostname": "client-host"
            })
            agents.heartbeat(agent_id, {"bases": [{
                "base_id": "file-base", "name": "File Base", "path": "C:/1C/FileBase"
            }], "sessions": []}, "127.0.0.2")

            credential_store = CredentialStore()
            token = credential_store.create(ClusterCredentials("admin", "secret"))
            events = EventStore(database)
            app = SimpleNamespace(state=SimpleNamespace(
                companies=companies,
                nodes=nodes,
                agents=agents,
                events=events,
                monitor=DistributedMonitor(nodes, companies, agents),
                credentials=credential_store,
                auth_cookie_name="control-center-auth",
                company_management_mode="central",
            ))
            request = FormRequest(app, cookie_name="control-center-auth", token=token, fields={
                "name": "Cross-source company",
                "description": "Shared across a node and workstation",
                "session_limit": "8",
                "mode": "warn",
                "base": [
                    base_key("node-source::127.0.0.1:1545", "cluster-1", "server-base"),
                    base_key("agent::agent-source", "", "file-base"),
                ],
            })

            response = asyncio.run(create_company(request))
            self.assertEqual(response.status_code, 303)
            self.assertIn("/companies", response.headers["location"])
            company = companies.list_companies()[0]
            self.assertEqual(company.mode, "warn")
            self.assertEqual(company.description, "Shared across a node and workstation")
            self.assertEqual(
                {(base.source_type, base.source_id, base.infobase_id) for base in company.bases},
                {("server_node", "node-source", "server-base"), ("client_agent", "agent-source", "file-base")},
            )
            endpoints = {base.server_endpoint for base in company.bases}
            self.assertEqual(endpoints, {"node-source::127.0.0.1:1545", "agent::agent-source"})
            created = events.list_events(event_type="company_created")
            self.assertEqual(len(created), 1)
            self.assertEqual(created[0]["company_name"], "Cross-source company")
            self.assertEqual(created[0]["user_name"], "admin")


if __name__ == "__main__":
    unittest.main()
