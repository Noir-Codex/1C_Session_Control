from __future__ import annotations

import asyncio
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

from control_center.agents.store import AgentStore
from control_center.events import EventStore
from control_center.monitor import DistributedMonitor
from control_center.nodes.store import NodeStore
from shared.auth import ClusterCredentials, CredentialStore
from shared.company_store import AssignedInfobase, CompanyStore
from shared.ui.routes import (
    base_key,
    dashboard_data,
    reported_companies,
    update_company_bases,
    update_company_details,
    update_control,
    update_reported_company_bases,
    update_reported_company_control,
    update_reported_company_details,
)
from control_center.ui.routes import templates as control_center_templates


class FormRequest:
    def __init__(self, app: SimpleNamespace, token: str | None, fields: dict[str, object]) -> None:
        self.app = app
        self.cookies = {"control-center-auth": token} if token else {}
        self.headers = {"content-type": "application/x-www-form-urlencoded"}
        self._body = urlencode(fields, doseq=True).encode("utf-8")

    async def body(self) -> bytes:
        return self._body


class LocalCompanyEditAcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        database = Path(self.temp_dir.name) / "control-center.db"
        self.nodes = NodeStore(database)
        self.agents = AgentStore(database)
        self.companies = CompanyStore(database)
        self.events = EventStore(database)
        self.node_snapshots = {
            "node-a": self._snapshot("node-a", 7, "a"),
            "node-b": self._snapshot("node-b", 7, "b"),
        }
        for node_id, snapshot in self.node_snapshots.items():
            self.nodes.register({
                "node_id": node_id,
                "name": node_id.upper(),
                "hostname": f"{node_id}.test",
                "capabilities": {"company_editing": True},
            })
            self.nodes.heartbeat(node_id, {
                "snapshot": snapshot,
                "capabilities": {"company_editing": True},
            }, "127.0.0.1")

        self.credentials = CredentialStore()
        self.token = self.credentials.create(ClusterCredentials("admin", "secret"))
        self.app = SimpleNamespace(state=SimpleNamespace(
            companies=self.companies,
            nodes=self.nodes,
            agents=self.agents,
            events=self.events,
            monitor=DistributedMonitor(self.nodes, self.companies, self.agents),
            credentials=self.credentials,
            auth_cookie_name="control-center-auth",
            company_management_mode="central",
        ))

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    @staticmethod
    def _snapshot(node_id: str, local_company_id: int, suffix: str) -> dict[str, object]:
        endpoint = f"10.0.0.{1 if suffix == 'a' else 2}:1545"
        base_ids = [f"{suffix}-live", f"{suffix}-free"]
        if suffix == "a":
            # This assignment remains in the company's last report when the
            # live topology stops reporting it, covering stale/offline rows.
            reported_base_ids = [*base_ids, "a-offline"]
        else:
            reported_base_ids = base_ids[:1]
        return {
            "servers": [{
                "server_name": f"RAS {node_id}",
                "endpoint": endpoint,
                "clusters": [{
                    "cluster": {"id": f"cluster-{suffix}", "name": f"Cluster {suffix.upper()}"},
                    "infobases": [
                        {"id": base_id, "name": f"Base {base_id}"}
                        for base_id in base_ids
                    ],
                    "sessions": [],
                }],
            }],
            "reported_companies": [{
                "company_id": local_company_id,
                "company_name": f"Local {suffix.upper()}",
                "description": f"Description {suffix.upper()}",
                "session_limit": 5,
                "mode": "warn",
                "offline_policy": "reserve",
                "reservation_seconds": 120,
                "enforcement_enabled": False,
                "excluded_users": ["robot"],
                "bases": [{
                    "server_endpoint": endpoint,
                    "cluster_id": f"cluster-{suffix}",
                    "infobase_id": base_id,
                    "infobase_name": f"Base {base_id}",
                } for base_id in reported_base_ids],
            }],
        }

    def _request(self, fields: dict[str, object] | None = None, *, authenticated: bool = True) -> FormRequest:
        return FormRequest(self.app, self.token if authenticated else None, fields or {})

    def _run(self, handler, company_key: str, fields: dict[str, object] | None = None, *, authenticated: bool = True):
        return asyncio.run(handler(self._request(fields, authenticated=authenticated), company_key))

    @staticmethod
    def _query(response) -> dict[str, list[str]]:
        return parse_qs(urlsplit(response.headers["location"]).query)

    def _node_command_delivery(self, node_id: str) -> list[dict[str, object]]:
        capabilities = {"company_editing": node_id != "node-old"}
        return self.nodes.heartbeat(node_id, {
            "snapshot": self.node_snapshots[node_id],
            "capabilities": capabilities,
        }, "127.0.0.1")

    def _base_key(self, node_id: str, base_id: str) -> str:
        suffix = "a" if node_id == "node-a" else "b"
        endpoint = f"{node_id}::10.0.0.{1 if suffix == 'a' else 2}:1545"
        return base_key(endpoint, f"cluster-{suffix}", base_id)

    def test_reported_companies_preserve_extended_fields_and_old_snapshot_defaults(self) -> None:
        old_companies, old_sources = reported_companies([{
            "id": "node-old",
            "snapshot": {"reported_companies": [
                {"company_id": 3, "company_name": "Old format"},
                {"company_id": "def:4", "company_name": "Malformed local ID"},
            ]},
        }])
        self.assertEqual(len(old_companies), 1, "legacy snapshots remain visible but malformed local IDs are ignored")
        self.assertEqual(old_companies[0].description, "")
        self.assertEqual(old_companies[0].mode, "monitor")
        self.assertEqual(old_companies[0].offline_policy, "last_policy")
        self.assertEqual(old_companies[0].reservation_seconds, 300)
        self.assertEqual(old_sources["node-old:3"]["local_company_id"], "3")

        extended_companies, _ = reported_companies([{
            "id": "node-new",
            "snapshot": {"reported_companies": [{
                "company_id": 4,
                "company_name": "Extended",
                "description": "Local description",
                "session_limit": 19,
                "mode": "warn",
                "offline_policy": "reserve",
                "reservation_seconds": 900,
                "excluded_users": ["batch"],
            }]},
        }])
        extended = extended_companies[0]
        self.assertEqual((extended.description, extended.session_limit), ("Local description", 19))
        self.assertEqual((extended.mode, extended.offline_policy, extended.reservation_seconds), ("warn", "reserve", 900))
        self.assertEqual(extended.excluded_users, ("batch",))

    def test_local_company_routes_require_authentication_and_central_mode(self) -> None:
        handlers_and_fields = [
            (update_reported_company_details, {"name": "Renamed", "description": ""}),
            (update_reported_company_control, {
                "session_limit": "7", "mode": "warn", "offline_policy": "reserve",
                "reservation_seconds": "60", "excluded_users": "",
            }),
            (update_reported_company_bases, {"base": [self._base_key("node-a", "a-live")]}),
        ]
        for handler, fields in handlers_and_fields:
            with self.subTest(handler=handler.__name__, case="unauthenticated"):
                response = self._run(handler, "node-a:7", fields, authenticated=False)
                self.assertEqual(response.status_code, 303)
                self.assertIn("error", self._query(response))
                self.assertEqual(self.nodes.get_node("node-a")["commands"], [])

        for handler, fields in handlers_and_fields:
            with self.subTest(handler=handler.__name__, case="not-central"):
                self.app.state.company_management_mode = "local"
                response = self._run(handler, "node-a:7", fields)
                self.assertEqual(response.status_code, 303)
                self.assertIn("Control Center", self._query(response).get("error", [""])[0])
                self.assertEqual(self.nodes.get_node("node-a")["commands"], [])
        self.app.state.company_management_mode = "central"

    def test_missing_or_spoofed_company_identity_is_rejected_without_queueing(self) -> None:
        for key in ("node-a:99", "node-foreign:7", "node-b:99"):
            with self.subTest(company_key=key):
                response = self._run(update_reported_company_details, key, {
                    "name": "Spoof", "description": "", "node_id": "node-a", "target_id": "node-a",
                })
                self.assertEqual(response.status_code, 303)
                self.assertIn("error", self._query(response))
        self.assertEqual(self.nodes.get_node("node-a")["commands"], [])
        self.assertEqual(self.nodes.get_node("node-b")["commands"], [])

        # A posted target is ignored: the server derives both target and local
        # ID from the authenticated current heartbeat view.
        response = self._run(update_reported_company_details, "node-a:7", {
            "name": "Renamed A", "description": "A desc", "node_id": "node-b",
            "target_id": "node-b", "company_id": "700",
        })
        self.assertEqual(response.status_code, 303)
        spoof_message = self._query(response).get("message", [""])[0]
        self.assertIn("применяются автоматически", spoof_message)
        self.assertIn("после ответа узла", spoof_message)
        self.assertNotIn("подтверждения", spoof_message.lower())
        delivery_a = self._node_command_delivery("node-a")
        delivery_b = self._node_command_delivery("node-b")
        self.assertEqual(len(delivery_a), 1)
        self.assertEqual(delivery_b, [])
        self.assertEqual(delivery_a[0]["payload"], {
            "company_id": 7, "section": "details", "name": "Renamed A", "description": "A desc",
        })
        self.nodes.acknowledge("node-a", int(delivery_a[0]["id"]), True, "applied")

    def test_details_and_control_updates_queue_exact_section_payload_to_source_node(self) -> None:
        details = self._run(update_reported_company_details, "node-a:7", {
            "name": "Local A edited", "description": "Updated locally",
        })
        self.assertEqual(details.status_code, 303)
        online_message = self._query(details).get("message", [""])[0]
        self.assertIn("применяются автоматически", online_message)
        self.assertIn("после ответа узла", online_message)
        self.assertNotIn("подтверждения", online_message.lower())
        self.assertNotIn("очеред", online_message.lower())
        delivered = self._node_command_delivery("node-a")
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]["type"], "update_company")
        self.assertEqual(delivered[0]["payload"], {
            "company_id": 7, "section": "details", "name": "Local A edited", "description": "Updated locally",
        })
        self.nodes.acknowledge("node-a", int(delivered[0]["id"]), True, "applied")
        self.assertEqual(self._node_command_delivery("node-b"), [])

        control = self._run(update_reported_company_control, "node-a:7", {
            "session_limit": "21", "mode": "enforce", "offline_policy": "deny_new",
            "reservation_seconds": "600", "excluded_users": "robot\nservice\nROBOT",
        })
        self.assertEqual(control.status_code, 303)
        delivered = self._node_command_delivery("node-a")
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]["type"], "update_company")
        self.assertEqual(delivered[0]["payload"], {
            "company_id": 7, "section": "control", "session_limit": 21, "mode": "enforce",
            "offline_policy": "deny_new", "reservation_seconds": 600, "excluded_users": ["robot", "service"],
        })
        self.nodes.acknowledge("node-a", int(delivered[0]["id"]), True, "applied")
        self.assertEqual(self._node_command_delivery("node-b"), [])

    def test_base_edits_use_only_source_node_bases_and_preserve_existing_offline_assignment(self) -> None:
        live_key = self._base_key("node-a", "a-live")
        offline_key = self._base_key("node-a", "a-offline")
        foreign_key = self._base_key("node-b", "b-live")

        rejected = self._run(update_reported_company_bases, "node-a:7", {"base": [live_key, foreign_key]})
        self.assertEqual(rejected.status_code, 303)
        self.assertIn("error", self._query(rejected))
        self.assertEqual(self.nodes.get_node("node-a")["commands"], [])

        accepted = self._run(update_reported_company_bases, "node-a:7", {"base": [live_key, offline_key]})
        self.assertEqual(accepted.status_code, 303)
        delivered = self._node_command_delivery("node-a")
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]["payload"]["company_id"], 7)
        self.assertEqual(delivered[0]["payload"]["section"], "bases")
        assignments = delivered[0]["payload"]["bases"]
        self.assertEqual(
            sorted((base["endpoint"], base["cluster_id"], base["infobase_id"], base["infobase_name"]) for base in assignments),
            sorted([
                ("10.0.0.1:1545", "cluster-a", "a-live", "Base a-live"),
                ("10.0.0.1:1545", "cluster-a", "a-offline", "Base a-offline"),
            ]),
        )
        self.nodes.acknowledge("node-a", int(delivered[0]["id"]), True, "applied")
        self.assertEqual(self._node_command_delivery("node-b"), [])

    def test_empty_base_edit_is_rejected_so_local_company_is_not_dropped(self) -> None:
        response = self._run(update_reported_company_bases, "node-a:7", {})
        self.assertEqual(response.status_code, 303)
        self.assertIn("error", self._query(response))
        self.assertEqual(self.nodes.get_node("node-a")["commands"], [])
        # The source still reports its local company after the failed request.
        companies = self.nodes.get_node("node-a")["snapshot"]["reported_companies"]
        self.assertEqual(companies[0]["company_id"], 7)

    def test_disabled_node_rejects_but_offline_enabled_node_queues_pending_update(self) -> None:
        self.nodes.set_enabled("node-a", False)
        disabled = self._run(update_reported_company_details, "node-a:7", {"name": "Rejected", "description": ""})
        self.assertEqual(disabled.status_code, 303)
        self.assertIn("error", self._query(disabled))
        self.assertEqual(self.nodes.get_node("node-a")["commands"], [])

        self.nodes.set_enabled("node-a", True)
        old_last_seen = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        with closing(self.nodes._connect()) as connection, connection:
            connection.execute("UPDATE server_nodes SET last_seen = ? WHERE id = ?", (old_last_seen, "node-a"))
        self.assertFalse(self.nodes.get_node("node-a")["online"])

        response = self._run(update_reported_company_details, "node-a:7", {"name": "Queued offline", "description": ""})
        self.assertEqual(response.status_code, 303)
        offline_message = self._query(response).get("message", [""])[0]
        self.assertIn("автоматически применятся после восстановления связи", offline_message)
        self.assertNotIn("подтверждения", offline_message.lower())
        self.assertNotIn("очеред", offline_message.lower())
        pending = self.nodes.get_node("node-a")["commands"]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["status"], "pending")
        self.assertEqual(self.nodes.get_node("node-b")["commands"], [])

        # Simulate the source returning: its next heartbeat receives its own
        # queued command; no other node can claim it.
        delivery_a = self._node_command_delivery("node-a")
        self.assertEqual(len(delivery_a), 1)
        self.assertEqual(delivery_a[0]["payload"]["company_id"], 7)
        self.assertEqual(self._node_command_delivery("node-b"), [])
        self.nodes.acknowledge("node-a", int(delivery_a[0]["id"]), True, "applied after reconnect")

    def test_reported_local_company_editor_is_gated_by_node_capability(self) -> None:
        current_data = dashboard_data(self._request(), ClusterCredentials("admin", "secret"))
        current_company = next(item for item in current_data["companies"] if str(item["id"]) == "node-a:7")
        self.assertTrue(current_company["source_company_editing"])
        current_html = control_center_templates.env.get_template("company_detail.html").render(**{
            **current_data,
            "company": current_company,
            "app_role": "control_center",
            "cluster_user": "admin",
            "page_title": current_company["name"],
            "page_description": "Локальная компания",
            "active_page": "companies",
            "api_status": "ONLINE",
            "product_version": "1.0.0",
            "notification_count": 0,
            "message": None,
            "page_error": None,
        })
        self.assertIn('data-open-dialog="edit-company"', current_html)
        self.assertIn('action="/companies/node-a:7/local/details"', current_html)
        self.assertIn('action="/companies/node-a:7/local/control"', current_html)
        self.assertIn('action="/companies/node-a:7/local/bases"', current_html)
        self.assertNotIn('id="delete-company"', current_html)
        self.assertIn("узел применяет их автоматически", current_html)
        self.assertNotIn("после подтверждения", current_html.lower())
        self.assertNotIn("подтверждения узлом", current_html.lower())
        self.assertIn("Base a-free", current_html)
        self.assertNotIn("Base b-live", current_html, "local company picker must stay within the exact source node")

        snapshot = self._snapshot("node-old", 8, "b")
        self.nodes.register({"node_id": "node-old", "name": "OLD", "hostname": "old.test"})
        self.nodes.heartbeat("node-old", {"snapshot": snapshot, "capabilities": {}}, "127.0.0.1")
        self.node_snapshots["node-old"] = snapshot

        data = dashboard_data(self._request(), ClusterCredentials("admin", "secret"))
        company = next(item for item in data["companies"] if str(item["id"]) == "node-old:8")
        self.assertFalse(company["source_company_editing"])
        html = control_center_templates.env.get_template("company_detail.html").render(**{
            **data,
            "company": company,
            "app_role": "control_center",
            "cluster_user": "admin",
            "page_title": company["name"],
            "page_description": "Локальная компания",
            "active_page": "companies",
            "api_status": "ONLINE",
            "product_version": "1.0.0",
            "notification_count": 0,
            "message": None,
            "page_error": None,
        })
        self.assertIn("Обновите Server Node, чтобы редактировать эту локальную компанию", html)
        self.assertNotIn('data-open-dialog="edit-company"', html)
        self.assertNotIn('id="edit-company"', html)

        response = self._run(update_reported_company_details, "node-old:8", {
            "name": "Should not queue", "description": "",
        })
        self.assertEqual(response.status_code, 303)
        self.assertIn("error", self._query(response))
        self.assertEqual(self.nodes.get_node("node-old")["commands"], [])

    def test_delimited_malformed_local_id_cannot_alias_prefix_node_or_target_wrong_node(self) -> None:
        malformed_snapshot = self._snapshot("prefix-node", 4, "a")
        malformed_snapshot["reported_companies"][0]["company_id"] = "4:7"
        malformed_snapshot["reported_companies"][0]["company_name"] = "Malformed alias"
        valid_snapshot = self._snapshot("prefix-node:4", 7, "b")
        self.nodes.register({
            "node_id": "prefix-node", "name": "PREFIX", "hostname": "prefix.test",
            "capabilities": {"company_editing": True},
        })
        self.nodes.heartbeat("prefix-node", {
            "snapshot": malformed_snapshot, "capabilities": {"company_editing": True},
        }, "127.0.0.1")
        self.nodes.register({
            "node_id": "prefix-node:4", "name": "PREFIX-4", "hostname": "prefix-4.test",
            "capabilities": {"company_editing": True},
        })
        self.nodes.heartbeat("prefix-node:4", {
            "snapshot": valid_snapshot, "capabilities": {"company_editing": True},
        }, "127.0.0.1")

        reported, sources = reported_companies(self.nodes.list_nodes())
        self.assertEqual([company.id for company in reported if str(company.id).startswith("prefix-node:")], ["prefix-node:4:7"])
        self.assertEqual(sources["prefix-node:4:7"]["id"], "prefix-node:4")
        self.assertEqual(sources["prefix-node:4:7"]["local_company_id"], "7")

        response = self._run(update_reported_company_details, "prefix-node:4:7", {
            "name": "Valid nested node", "description": "",
        })
        self.assertEqual(response.status_code, 303)
        self.assertIn("message", self._query(response))
        valid_delivery = self.nodes.heartbeat("prefix-node:4", {
            "snapshot": valid_snapshot, "capabilities": {"company_editing": True},
        }, "127.0.0.1")
        malformed_delivery = self.nodes.heartbeat("prefix-node", {
            "snapshot": malformed_snapshot, "capabilities": {"company_editing": True},
        }, "127.0.0.1")
        self.assertEqual(len(valid_delivery), 1)
        self.assertEqual(valid_delivery[0]["payload"]["company_id"], 7)
        self.assertEqual(malformed_delivery, [])
        self.nodes.acknowledge("prefix-node:4", int(valid_delivery[0]["id"]), True, "applied")

    def test_existing_central_company_endpoints_still_edit_center_store(self) -> None:
        central_id = self.companies.create_company("Central company")
        details = asyncio.run(update_company_details(self._request({
            "name": "Central renamed", "description": "Still central",
        }), central_id))
        self.assertEqual(details.status_code, 303)
        control = asyncio.run(update_control(self._request({
            "session_limit": "14", "mode": "enforce", "offline_policy": "reserve",
            "reservation_seconds": "900", "excluded_users": "service",
        }), central_id))
        self.assertEqual(control.status_code, 303)
        free_key = self._base_key("node-a", "a-free")
        bases = asyncio.run(update_company_bases(self._request({"base": [free_key]}), central_id))
        self.assertEqual(bases.status_code, 303)

        central = next(item for item in self.companies.list_companies() if item.id == central_id)
        self.assertEqual((central.name, central.description), ("Central renamed", "Still central"))
        self.assertEqual((central.session_limit, central.mode, central.offline_policy), (14, "enforce", "reserve"))
        self.assertEqual(central.reservation_seconds, 900)
        self.assertEqual(len(central.bases), 1)
        self.assertEqual(self.nodes.get_node("node-a")["commands"], [])
        self.assertEqual(self.nodes.get_node("node-b")["commands"], [])


if __name__ == "__main__":
    unittest.main()
