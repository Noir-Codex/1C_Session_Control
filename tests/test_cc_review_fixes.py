"""Regression tests for the Control Center review fixes (CC-dev, 2026-11-27)."""
from __future__ import annotations

import os
import sqlite3
import ssl
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from control_center.agents.store import AgentStore
from control_center.application import create_app
from control_center.events import EventStore
from control_center.monitor import DistributedMonitor, company_enforcing
from control_center.nodes.store import NodeStore, NodeStoreError
from control_center.registration import RegistrationCodeStore
from control_center.settings import (
    CenterSettings,
    admin_password_is_default,
    hash_admin_password,
    local_health_ssl_context,
    save_center_settings,
    load_center_settings,
    verify_admin_password,
)
from control_center.snapshots import normalize_node_snapshot
from control_center.ui import routes as center_routes
from shared.company_store import AssignedInfobase, CompanyStore

GOOD_SNAPSHOT = {
    "servers": [{
        "endpoint": "127.0.0.1:1545",
        "server_name": "srv",
        "clusters": [{
            "cluster": {"id": "c1", "name": "Cluster"},
            "infobases": [{"id": "b1", "name": "Base"}],
            "sessions": [
                {"id": "s1", "infobase_id": "b1", "user_name": "ivan", "app_id": "1CV8C",
                 "started_at": "2026-11-27T10:00:00"},
                {"id": "s2", "infobase_id": "b1", "user_name": "job", "app_id": "BackgroundJob"},
            ],
        }],
    }],
    "errors": [],
}


class CenterAppCase(unittest.TestCase):
    def setUp(self) -> None:
        center_routes._login_failures.clear()
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.env = patch.dict(os.environ, {
            "SESSION_CONTROL_CONFIG": str(root / "config" / "config.toml"),
            "SESSION_CONTROL_DATA_DIR": str(root / "data"),
        }, clear=False)
        self.env.start()
        for key in ("SESSION_CONTROL_ADMIN_USER", "SESSION_CONTROL_ADMIN_PASSWORD",
                    "SESSION_CONTROL_BIND_HOST", "SESSION_CONTROL_PORT",
                    "SESSION_CONTROL_TLS_CERTFILE", "SESSION_CONTROL_TLS_KEYFILE"):
            os.environ.pop(key, None)
        self.app = create_app()
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self.env.stop()
        self.directory.cleanup()
        center_routes._login_failures.clear()

    def login(self, username: str = "admin", password: str = "admin"):
        return self.client.post("/login", data={"username": username, "password": password}, follow_redirects=False)

    def register_node(self, node_id: str = "n1") -> str:
        code = self.app.state.registration_codes.create("server_node")[1]
        response = self.client.post("/api/v1/nodes/register", json={
            "registration_token": code, "node_id": node_id, "hostname": "srv"})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["node_token"]


class AuthenticationTests(CenterAppCase):
    def test_cyrillic_credentials_are_accepted(self) -> None:
        settings = self.app.state.settings
        self.app.state.settings = CenterSettings(
            admin_username="Администратор",
            admin_password=hash_admin_password("очень-длинный-пароль"),
            agent_registration_token=settings.agent_registration_token,
        )
        self.assertEqual(self.login("Администратор", "очень-длинный-пароль").status_code, 303)
        failed = self.login("Администратор", "неверный")
        self.assertEqual(failed.status_code, 401)
        self.assertNotIn("non-ASCII", failed.text)

    def test_repeated_failures_temporarily_block_login(self) -> None:
        for _ in range(5):
            self.assertEqual(self.login("admin", "wrong").status_code, 401)
        blocked = self.login("admin", "admin")
        self.assertEqual(blocked.status_code, 401)
        self.assertIn("слишком много", blocked.text)

    def test_default_password_warning_and_session_rotation_on_change(self) -> None:
        self.assertEqual(self.login().status_code, 303)
        self.assertIn("data-admin-password-warning", self.client.get("/").text)
        other = TestClient(self.app)
        other.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=False)
        settings = self.app.state.settings
        response = self.client.post("/settings", data={
            "admin_username": "admin", "admin_password": "new-strong-password-1",
            "log_file": str(settings.log_file), "component_offline_seconds": "60",
            "bind_host": "127.0.0.1", "port": "8000",
        }, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn("message", response.headers["location"])
        stored = load_center_settings(Path(os.environ["SESSION_CONTROL_CONFIG"])).admin_password
        self.assertTrue(stored.startswith("pbkdf2_sha256$"))
        self.assertNotIn("new-strong-password-1", Path(os.environ["SESSION_CONTROL_CONFIG"]).read_text(encoding="utf-8"))
        # The administrator who changed the password stays signed in, others are logged out.
        page = self.client.get("/settings")
        self.assertNotIn("data-admin-password-warning", page.text)
        self.assertIn('action="/settings"', page.text)
        self.assertIn('action="/login"', other.get("/").text)


class ComponentApiTests(CenterAppCase):
    def test_invalid_protocol_version_is_client_error(self) -> None:
        token = self.register_node()
        headers = {"Authorization": f"Bearer {token}"}
        for version in ("abc", True, [1], {"v": 1}):
            response = self.client.post("/api/v1/nodes/n1/heartbeat", headers=headers,
                                        json={"protocol_version": version})
            self.assertEqual(response.status_code, 400, version)
        self.assertEqual(self.client.post("/api/v1/nodes/n1/heartbeat", headers=headers,
                                          json={"protocol_version": 99}).status_code, 409)

    def test_rejected_identity_does_not_burn_registration_code(self) -> None:
        code = self.app.state.registration_codes.create("server_node")[1]
        bad = self.client.post("/api/v1/nodes/register", json={
            "registration_token": code, "node_id": "bad/id?x", "hostname": "srv"})
        self.assertEqual(bad.status_code, 400)
        good = self.client.post("/api/v1/nodes/register", json={
            "registration_token": code, "node_id": "n1", "hostname": "srv"})
        self.assertEqual(good.status_code, 201)

    def test_reregistration_rotates_token_and_requires_new_code(self) -> None:
        first = self.register_node()
        second = self.register_node()
        self.assertNotEqual(first, second)
        self.assertFalse(self.app.state.nodes.authenticate("n1", first))
        self.assertTrue(self.app.state.nodes.authenticate("n1", second))
        reused = self.client.post("/api/v1/nodes/register", json={
            "registration_token": "used-or-invalid", "node_id": "n1", "hostname": "srv"})
        self.assertEqual(reused.status_code, 403)

    def test_malformed_snapshot_does_not_break_policies_or_ui(self) -> None:
        token_good = self.register_node("good")
        token_bad = self.register_node("bad")
        self.client.post("/api/v1/nodes/good/heartbeat", headers={"Authorization": f"Bearer {token_good}"},
                         json={"snapshot": GOOD_SNAPSHOT})
        malformed = {"servers": [{"endpoint": "x", "clusters": [{"cluster": None, "sessions": [None, 5],
                                                                   "infobases": "oops"}, 7]}, "junk"]}
        response = self.client.post("/api/v1/nodes/bad/heartbeat", headers={"Authorization": f"Bearer {token_bad}"},
                                    json={"snapshot": malformed})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.login().status_code, 303)
        for path in ("/", "/nodes", "/nodes/bad", "/sessions", "/infobases", "/api/dashboard"):
            self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_routine_heartbeats_are_not_journaled(self) -> None:
        token = self.register_node()
        headers = {"Authorization": f"Bearer {token}"}
        for _ in range(5):
            self.client.post("/api/v1/nodes/n1/heartbeat", headers=headers, json={"snapshot": GOOD_SNAPSHOT})
        self.client.post("/api/v1/nodes/n1/heartbeat", headers=headers, json={"error": "RAS недоступен"})
        self.client.post("/api/v1/nodes/n1/heartbeat", headers=headers, json={"error": "RAS недоступен"})
        self.client.post("/api/v1/nodes/n1/heartbeat", headers=headers, json={"snapshot": GOOD_SNAPSHOT})
        heartbeats = self.app.state.events.list_events({"event_type": "heartbeat"})
        self.assertEqual([item["result"] for item in heartbeats], ["recovered", "degraded"])

    def test_ui_command_allowlist(self) -> None:
        self.register_node()
        self.assertEqual(self.login().status_code, 303)
        for command_type in ("create_company", "update_company", "apply_settings", "enable_control"):
            response = self.client.post("/nodes/n1/commands", data={
                "command_type": command_type, "target_id": "n1", "name": "x"}, follow_redirects=False)
            self.assertIn("error", response.headers["location"], command_type)
        self.assertEqual(self.app.state.nodes.get_node("n1")["commands"], [])
        allowed = self.client.post("/nodes/n1/commands", data={
            "command_type": "refresh_state", "target_id": "n1"}, follow_redirects=False)
        self.assertIn("message", allowed.headers["location"])


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "cc.db"

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_expired_commands_are_failed_and_not_delivered(self) -> None:
        nodes = NodeStore(self.database)
        nodes.register({"node_id": "n1", "hostname": "srv"})
        stale = nodes.queue_command("n1", "terminate_session", {"session_id": "s"})
        fresh = nodes.queue_command("n1", "refresh_state")
        past = (datetime.now(timezone.utc) - timedelta(minutes=61)).isoformat()
        with sqlite3.connect(self.database) as connection:
            connection.execute("UPDATE node_commands SET expires_at = ? WHERE id = ?", (past, stale))
        delivered = nodes.heartbeat("n1", {"snapshot": GOOD_SNAPSHOT}, "127.0.0.1")
        self.assertEqual([item["id"] for item in delivered], [fresh])
        self.assertEqual(delivered[0]["target_id"], "n1")
        self.assertTrue(delivered[0]["created_at"])
        commands = {item["id"]: item for item in nodes.get_node("n1")["commands"]}
        self.assertEqual((commands[stale]["status"], commands[stale]["result"]), ("failed", "expired"))
        with self.assertRaises(NodeStoreError):
            nodes.acknowledge("n1", stale, True, "late")

    def test_terminate_ttl_is_one_hour_and_other_commands_one_day(self) -> None:
        nodes = NodeStore(self.database)
        nodes.register({"node_id": "n1", "hostname": "srv"})
        terminate = nodes.queue_command("n1", "terminate_session", {})
        refresh = nodes.queue_command("n1", "refresh_state")
        with sqlite3.connect(self.database) as connection:
            rows = dict(connection.execute(
                "SELECT id, julianday(expires_at) - julianday(created_at) FROM node_commands").fetchall())
        self.assertAlmostEqual(rows[terminate] * 24, 1.0, places=3)
        self.assertAlmostEqual(rows[refresh], 1.0, places=3)

    def test_agent_commands_expire_too(self) -> None:
        agents = AgentStore(self.database)
        agents.register({"agent_id": "a1", "hostname": "pc"})
        stale = agents.queue_command("a1", "terminate_session", {})
        past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        with sqlite3.connect(self.database) as connection:
            connection.execute("UPDATE agent_commands SET expires_at = ? WHERE id = ?", (past, stale))
        self.assertEqual(agents.heartbeat("a1", {}, "127.0.0.1")["commands"], [])

    def test_monitor_mode_with_legacy_flag_is_not_enforcing(self) -> None:
        companies = CompanyStore(self.database)
        nodes = NodeStore(self.database)
        agents = AgentStore(self.database)
        nodes.register({"node_id": "n1", "hostname": "srv"})
        nodes.heartbeat("n1", {"snapshot": GOOD_SNAPSHOT}, "127.0.0.1")
        base = AssignedInfobase(
            server_endpoint="n1::127.0.0.1:1545", cluster_id="c1", infobase_id="b1",
            infobase_name="Base", source_type="server_node", source_id="n1",
        )
        company_id = companies.create_company("Ops", bases=(base,), session_limit=5)
        # Legacy combination: mode=monitor with enforcement_enabled=1.
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                "UPDATE companies SET mode = 'monitor', enforcement_enabled = 1 WHERE id = ?", (company_id,))
        company = next(item for item in companies.list_companies() if item.id == company_id)
        self.assertEqual((company.mode, company.enforcement_enabled), ("monitor", True))
        monitor = DistributedMonitor(nodes, companies, agents)
        self.assertFalse(company_enforcing(company))
        self.assertFalse(company_enforcing({"mode": "warn"}))
        [policy] = monitor.policies_for_node("n1")
        self.assertFalse(policy["limit_active"])
        self.assertEqual(policy["limit"], 0)
        companies.update_control_settings(company_id, 5, True, "", mode="enforce")
        [policy] = monitor.policies_for_node("n1")
        self.assertTrue(policy["limit_active"])
        self.assertEqual(policy["limit"], 5)
        self.assertEqual(monitor.user_session_count(
            next(item for item in companies.list_companies() if item.id == company_id)), 1)

    def test_registration_code_release(self) -> None:
        codes = RegistrationCodeStore(self.database)
        _, code, _ = codes.create("server_node")
        self.assertTrue(codes.consume("server_node", code))
        self.assertFalse(codes.consume("server_node", code))
        self.assertTrue(codes.release("server_node", code))
        self.assertTrue(codes.consume("server_node", code))
        self.assertFalse(codes.release("client_agent", code))

    def test_event_journal_is_pruned(self) -> None:
        events = EventStore(self.database)
        events.record("old", occurred_at=datetime.now(timezone.utc) - timedelta(days=400))
        for index in range(5):
            events.record("recent", description=str(index))
        self.assertEqual(events.prune(retention_days=180, max_rows=3), 3)
        remaining = events.list_events({})
        self.assertEqual(len(remaining), 3)
        self.assertEqual({item["event_type"] for item in remaining}, {"recent"})


class SettingsAndSnapshotTests(unittest.TestCase):
    def test_password_hash_roundtrip_and_legacy_plaintext(self) -> None:
        stored = hash_admin_password("Пароль-123456")
        self.assertTrue(verify_admin_password("Пароль-123456", stored))
        self.assertFalse(verify_admin_password("пароль-123456", stored))
        self.assertTrue(verify_admin_password("legacy", "legacy"))
        self.assertTrue(admin_password_is_default(CenterSettings(admin_password=hash_admin_password("admin"))))
        self.assertFalse(admin_password_is_default(CenterSettings(admin_password=stored)))

    def test_save_never_writes_plaintext_password(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            save_center_settings(path, CenterSettings(admin_password="plain-secret-value"))
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("plain-secret-value", text)
            self.assertTrue(verify_admin_password("plain-secret-value", load_center_settings(path).admin_password))

    def test_invalid_numbers_in_config_raise_configuration_error(self) -> None:
        from control_center.settings import CenterConfigurationError
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            path.write_text('port = "abc"\n', encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True), self.assertRaises(CenterConfigurationError):
                load_center_settings(path)

    def test_local_health_context_skips_hostname_but_verifies_chain(self) -> None:
        self.assertIsNone(local_health_ssl_context(CenterSettings()))
        with tempfile.TemporaryDirectory() as directory:
            cert = Path(directory) / "c.pem"
            key = Path(directory) / "k.pem"
            cert.write_text("not a certificate", encoding="utf-8")
            key.write_text("k", encoding="utf-8")
            context = local_health_ssl_context(CenterSettings(tls_certfile=cert, tls_keyfile=key))
        self.assertIsNotNone(context)
        self.assertFalse(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_normalize_snapshot_drops_garbage(self) -> None:
        snapshot = normalize_node_snapshot({"servers": [None, {"clusters": [{"cluster": None,
                                            "sessions": [None, {"session_id": "x", "base_id": "b"}]}]}]})
        cluster = snapshot["servers"][0]["clusters"][0]
        self.assertEqual(cluster["cluster"], {"id": "", "name": ""})
        self.assertEqual(cluster["sessions"][0]["id"], "x")
        self.assertEqual(cluster["sessions"][0]["infobase_id"], "b")
        self.assertEqual(cluster["infobases"], [])
        self.assertEqual(normalize_node_snapshot("junk"), {"servers": [], "errors": []})


class WindowsServiceTests(unittest.TestCase):
    def test_scm_start_hosts_service_instead_of_printing_usage(self) -> None:
        import sys
        import types
        from unittest.mock import MagicMock

        servicemanager = types.SimpleNamespace(
            Initialize=MagicMock(), PrepareToHostSingle=MagicMock(), StartServiceCtrlDispatcher=MagicMock())
        serviceutil = types.SimpleNamespace(HandleCommandLine=MagicMock())
        with patch.dict(sys.modules, {"servicemanager": servicemanager, "win32serviceutil": serviceutil}):
            from control_center.windows_service import run_service_command

            run_service_command(object, ["1CSessionControlCenter.exe"])
            servicemanager.StartServiceCtrlDispatcher.assert_called_once()
            serviceutil.HandleCommandLine.assert_not_called()
            run_service_command(object, ["1CSessionControlCenter.exe", "--startup", "auto", "install"])
            serviceutil.HandleCommandLine.assert_called_once()

    def test_installer_registers_automatic_start_and_stops_service_before_upgrade(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "installer" / "windows" / "control-center.iss").read_text(
            encoding="utf-8-sig")
        self.assertIn('"--service --startup auto install"', script)
        self.assertNotIn('"--service install --startup auto"', script)
        self.assertIn("config 1CSessionControlCenter start= auto", script)
        self.assertIn("function PrepareToInstall", script)
        self.assertIn("stop 1CSessionControlCenter", script)


if __name__ == "__main__":
    unittest.main()
