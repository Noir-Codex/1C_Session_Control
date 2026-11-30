"""Teamlead-added regression tests for cross-cutting fixes.

These cover the gaps the independent QA pass found after the
Control Center / Server Node / protocol audits: cross-origin POST
protection shared by both components, and the ``company_limit``
field now carried alongside each source's own quota.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from control_center.application import create_app
from control_center.monitor import DistributedMonitor
from control_center.ui import routes as center_routes
from shared.company_store import AssignedInfobase, CompanyStore


class CrossOriginProtectionTests(unittest.TestCase):
    """Verifies the Origin/Referer check added to both FastAPI apps.

    Control Center and Server Node can share a host on different
    ports; browsers treat that as same-site, so SameSite=Lax cookies
    do not stop one panel's page from POSTing to the other panel.
    """

    def setUp(self) -> None:
        center_routes._login_failures.clear()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.env = patch.dict(os.environ, {
            "SESSION_CONTROL_CONFIG": str(root / "config" / "config.toml"),
            "SESSION_CONTROL_DATA_DIR": str(root / "data"),
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        for key in ("SESSION_CONTROL_ADMIN_USER", "SESSION_CONTROL_ADMIN_PASSWORD",
                    "SESSION_CONTROL_BIND_HOST", "SESSION_CONTROL_PORT",
                    "SESSION_CONTROL_TLS_CERTFILE", "SESSION_CONTROL_TLS_KEYFILE"):
            os.environ.pop(key, None)
        self.app = create_app()
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(lambda: self.client.__exit__(None, None, None))

    def test_post_without_origin_or_referer_is_allowed(self) -> None:
        response = self.client.post("/login", data={"username": "admin", "password": "wrong"})
        # No CSRF rejection (403 from our middleware) for a request with no
        # Origin/Referer header at all; bad credentials give a different
        # status code, which is not what this test is checking.
        self.assertNotEqual(response.status_code, 403)

    def test_post_with_foreign_origin_is_rejected(self) -> None:
        response = self.client.post(
            "/login",
            data={"username": "admin", "password": "admin"},
            headers={"Origin": "http://evil.example:9999"},
        )
        self.assertEqual(response.status_code, 403)

    def test_post_with_matching_origin_is_allowed(self) -> None:
        response = self.client.post(
            "/login",
            data={"username": "admin", "password": "admin"},
            headers={"Origin": "http://testserver"},
        )
        self.assertNotEqual(response.status_code, 403)

    def test_get_requests_are_never_blocked_by_origin_check(self) -> None:
        response = self.client.get("/login", headers={"Origin": "http://evil.example"})
        self.assertNotEqual(response.status_code, 403)


class CompanyLimitPolicyFieldTests(unittest.TestCase):
    """company_limit should be published alongside each source's own quota."""

    def test_policies_for_node_includes_company_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "companies.db"
            bases = [AssignedInfobase(
                "node-1::127.0.0.1:1545", "cluster-1", "base-1", "УТ",
                source_type="server_node", source_id="node-1",
            )]
            companies = CompanyStore(database)
            companies.create_company("ООО Ромашка", bases=bases, session_limit=7, mode="enforce")

            class SnapshotNodeStore:
                def list_nodes(self):
                    return [{"id": "node-1", "online": True, "snapshot": {"servers": []}}]

            class EmptyAgentStore:
                def list_agents(self):
                    return []

            monitor = DistributedMonitor(SnapshotNodeStore(), companies, EmptyAgentStore())
            policies = monitor.policies_for_node("node-1")
            self.assertEqual(len(policies), 1)
            self.assertEqual(policies[0]["company_limit"], 7)
            self.assertIn("limit", policies[0])

    def test_agent_policy_includes_company_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "companies.db"
            bases = [AssignedInfobase(
                "agent::agent-1", "", "base-1", "Бухгалтерия",
                source_type="client_agent", source_id="agent-1", base_path="C:/Bases/buh",
            )]
            companies = CompanyStore(database)
            companies.create_company("ООО Ромашка", bases=bases, session_limit=5, mode="enforce")

            class EmptyNodeStore:
                def list_nodes(self):
                    return []

            class SnapshotAgentStore:
                def list_agents(self):
                    return [{"id": "agent-1", "online": True, "sessions": []}]

            monitor = DistributedMonitor(EmptyNodeStore(), companies, SnapshotAgentStore())
            policy = monitor.agent_policy("agent-1")
            self.assertEqual(policy["companies"][0]["company_limit"], 5)
            self.assertEqual(policy["company_limit"], 5)


if __name__ == "__main__":
    unittest.main()
