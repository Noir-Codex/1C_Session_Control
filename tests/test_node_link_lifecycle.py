"""Deliberate Server Node disconnection and detailed command statuses."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from control_center.agents.store import AgentStore
from control_center.monitor import DistributedMonitor
from control_center.nodes.store import NodeStore, NodeStoreError, describe_command
from server_node.runtime import ServerNodeRuntime
from server_node.storage import NodeConfig
from shared.company_store import CompanyStore

SNAPSHOT = {
    "servers": [{
        "server_name": "Local RAS",
        "endpoint": "127.0.0.1:1545",
        "clusters": [{
            "cluster": {"id": "c1", "name": "Кластер"},
            "infobases": [{"id": "b1", "name": "Бухгалтерия"}, {"id": "b2", "name": "ЗУП"}],
            "sessions": [{"id": "s1", "infobase_id": "b1", "user_name": "Иван", "app_id": "1CV8C"}],
        }],
    }],
}


class NodeDetachTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        database = Path(self.directory.name) / "state.db"
        self.nodes = NodeStore(database)
        self.companies = CompanyStore(database)
        self.agents = AgentStore(database)
        self.node_id, _token = self.nodes.register({"node_id": "n1", "name": "SERVER-01", "hostname": "srv"})
        self.nodes.heartbeat(self.node_id, {"snapshot": SNAPSHOT}, "127.0.0.1")

    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_detach_is_a_notice_not_a_component_error(self) -> None:
        pending = self.nodes.queue_command(self.node_id, "refresh_state")
        self.nodes.detach(self.node_id, "плановое обслуживание")

        node = self.nodes.get_node(self.node_id)
        self.assertEqual(node["state"], "DETACHED")
        self.assertEqual(node["status"], "Отключён на узле")
        self.assertFalse(node["online"])
        command = next(item for item in node["commands"] if item["id"] == pending)
        self.assertEqual(command["status"], "failed")
        self.assertEqual(command["status_label"], "Связь отключена на Server Node")

        state = DistributedMonitor(self.nodes, self.companies, self.agents).state()
        self.assertEqual(state["errors"], [])
        self.assertEqual(len(state["notices"]), 1)
        self.assertIn("отключил связь", state["notices"][0]["message"])
        self.assertIn("плановое обслуживание", state["notices"][0]["message"])

        with self.assertRaisesRegex(NodeStoreError, "отключил связь"):
            self.nodes.queue_command(self.node_id, "refresh_state")

    def test_next_heartbeat_clears_detached_state(self) -> None:
        self.nodes.detach(self.node_id)
        self.nodes.heartbeat(self.node_id, {"snapshot": SNAPSHOT}, "127.0.0.1")
        node = self.nodes.get_node(self.node_id)
        self.assertEqual(node["state"], "ONLINE")
        self.assertEqual(node["detached_at"], "")

    def test_center_disable_is_reported_as_notice(self) -> None:
        self.nodes.set_enabled(self.node_id, False)
        state = DistributedMonitor(self.nodes, self.companies, self.agents).state()
        self.assertEqual(state["errors"], [])
        self.assertEqual(state["notices"][0]["state"], "DISABLED")


class CommandStatusTests(unittest.TestCase):
    def test_statuses_describe_link_state(self) -> None:
        def label(status: str, state: str, result: str = "", kind: str = "refresh_state") -> str:
            return describe_command(
                {"id": 1, "command_type": kind, "status": status, "result": result},
                state=state, last_seen="",
            )["status_label"]

        self.assertEqual(label("completed", "ONLINE", "Связь с Control Center установлена. RAS x доступен"), "Связь установлена")
        self.assertEqual(
            label("completed", "ONLINE", "Связь с Control Center установлена. RAS x недоступен: timeout"),
            "Связь установлена, есть проблемы RAS",
        )
        self.assertEqual(label("failed", "OFFLINE", "expired"), "Связь потеряна: узел не ответил вовремя")
        self.assertEqual(label("pending", "OFFLINE"), "Ожидает: нет связи с узлом")
        self.assertEqual(label("pending", "ONLINE"), "Ожидает доставки")
        self.assertEqual(label("delivered", "OFFLINE"), "Связь потеряна после доставки")
        self.assertEqual(label("failed", "DISABLED", "Узел отключён до выполнения команды"), "Узел отключён в Control Center")
        self.assertEqual(label("completed", "ONLINE", "Сеанс s завершён", "terminate_session"), "Выполнена")

    def test_raw_result_is_preserved_for_expired_commands(self) -> None:
        described = describe_command(
            {"id": 1, "command_type": "refresh_state", "status": "failed", "result": "expired"},
            state="OFFLINE", last_seen="",
        )
        self.assertEqual(described["result"], "expired")
        self.assertIn("не подтвердил", described["result_display"])


class RefreshStateReportTests(unittest.TestCase):
    def _runtime(self, directory: str, provider) -> ServerNodeRuntime:
        config_path = Path(directory) / "node.json"
        NodeConfig(name="n").save(config_path)
        return ServerNodeRuntime(config_path, Path(directory), snapshot_provider=provider)

    def test_report_lists_each_ras_with_counts(self) -> None:
        revision = {"value": 1}
        lock = threading.Lock()

        def provider():
            with lock:
                revision["value"] += 1
                return {**SNAPSHOT, "errors": [], "last_updated": "2026-12-01T00:00:00Z", "revision": revision["value"]}

        with tempfile.TemporaryDirectory() as directory:
            report = self._runtime(directory, provider)._execute_command("refresh_state", {})
        self.assertIn("Связь с Control Center установлена", report)
        self.assertIn("RAS 127.0.0.1:1545 доступен: кластеров 1, баз 2, сеансов 1", report)

    def test_report_names_unreachable_ras(self) -> None:
        state = {
            "servers": [], "errors": [{"endpoint": "10.0.0.5:1545", "error": "нет ответа"}],
            "last_updated": "2026-12-01T00:00:00Z", "revision": 5,
        }
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory, lambda: dict(state))
            with patch.object(ServerNodeRuntime, "_wake_local_monitor"):
                report = runtime._refresh_state_report(wait_seconds=0.3)
        self.assertIn("RAS 10.0.0.5:1545 недоступен: нет ответа", report)
        self.assertIn("показаны последние данные", report)


if __name__ == "__main__":
    unittest.main()
