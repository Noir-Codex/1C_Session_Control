import tempfile
import unittest
from pathlib import Path

from control_center.agents.store import AgentStore
from control_center.monitor import DistributedMonitor, node_endpoint
from control_center.nodes.store import NodeStore
from shared.company_store import AssignedInfobase, CompanyStore


class ServerNodeTests(unittest.TestCase):
    def test_snapshot_is_aggregated_and_company_allowance_is_global(self):
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.db"
            companies = CompanyStore(database)
            agents = AgentStore(database)
            nodes = NodeStore(database)
            node_id, token = nodes.register({
                "node_id": "node-1", "name": "SERVER-01", "hostname": "SERVER-01"
            })
            self.assertTrue(nodes.authenticate(node_id, token))
            snapshot = {
                "servers": [{
                    "server_name": "Local RAS",
                    "endpoint": "127.0.0.1:1545",
                    "clusters": [{
                        "cluster": {"id": "cluster-1", "name": "Кластер"},
                        "infobases": [{"id": "base-1", "name": "Бухгалтерия", "cluster_id": "cluster-1"}],
                        "sessions": [
                            {"id": "old", "infobase_id": "base-1", "user_name": "Иван", "app_id": "1CV8C", "started_at": "2026-01-01T10:00:00"},
                            {"id": "new", "infobase_id": "base-1", "user_name": "Пётр", "app_id": "1CV8C", "started_at": "2026-01-01T11:00:00"},
                        ],
                    }],
                }],
            }
            nodes.heartbeat(node_id, {"snapshot": snapshot}, "127.0.0.1")
            company_id = companies.create_company("Компания")
            companies.replace_bases(company_id, [AssignedInfobase(
                node_endpoint(node_id, "127.0.0.1:1545"), "cluster-1", "base-1", "Бухгалтерия"
            )])
            companies.update_control_settings(company_id, 1, True, "")
            monitor = DistributedMonitor(nodes, companies, agents)
            company = companies.list_companies()[0]

            state = monitor.state()
            self.assertEqual(state["servers"][0]["endpoint"], "node-1::127.0.0.1:1545")
            self.assertEqual(monitor.user_session_count(company), 2)
            self.assertEqual(monitor.source_allowance(company, "node:node-1"), 1)
            self.assertEqual(monitor.policies_for_node(node_id)[0]["limit"], 1)


if __name__ == "__main__":
    unittest.main()
