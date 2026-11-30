import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from control_center.agents.store import AgentStore
from control_center.monitor import DistributedMonitor
from control_center.nodes.store import NodeStore
from shared.auth import ClusterCredentials
from shared.company_store import AssignedInfobase, Company, CompanyStore
from shared.ui.routes import available_bases as _available_bases
from shared.ui.routes import client_agent_bases as _client_agent_bases
from shared.ui.routes import company_views as _company_views
from shared.ui.routes import dashboard_data


class DashboardGroupingTests(unittest.TestCase):
    def test_all_bases_are_listed_and_company_sessions_are_aggregated(self) -> None:
        snapshots = [
            {
                "server_name": "SRV-1C01",
                "endpoint": "127.0.0.1:1545",
                "clusters": [
                    {
                        "cluster": {"id": "cluster", "name": "Локальный кластер"},
                        "infobases": [
                            {"id": "base-1", "name": "Первая"},
                            {"id": "base-2", "name": "Вторая"},
                        ],
                        "sessions": [
                            {
                                "id": "session",
                                "infobase_id": "base-2",
                                "infobase_name": "Вторая",
                                "user_name": "User",
                                "app_id": "1CV8C",
                            }
                        ],
                    }
                ],
            }
        ]
        bases = _available_bases(snapshots)
        company = Company(
            id=1,
            name="Компания",
            session_limit=5,
            bases=(
                AssignedInfobase("127.0.0.1:1545", "cluster", "base-1", "Первая"),
                AssignedInfobase("127.0.0.1:1545", "cluster", "base-2", "Вторая"),
            ),
        )

        views = _company_views((company,), bases)

        self.assertEqual(len(bases), 2)
        self.assertEqual(
            {base["infobase_name"]: base["session_count"] for base in bases},
            {"Первая": 0, "Вторая": 1},
        )
        self.assertEqual(len(views[0]["sessions"]), 1)
        self.assertEqual(
            views[0]["sessions"][0]["app_name"],
            "1С:Предприятие (тонкий клиент)",
        )
        self.assertEqual(views[0]["session_limit"], 5)
        self.assertEqual(views[0]["remaining_sessions"], 4)
        self.assertFalse(views[0]["over_limit"])

    def test_client_agent_bases_share_company_accounting_and_hide_offline_sessions(self) -> None:
        server_bases = _available_bases([{
            "server_name": "RAS-01",
            "endpoint": "node-01::127.0.0.1:1545",
            "node_id": "node-01",
            "node_name": "Server Node 01",
            "clusters": [{
                "cluster": {"id": "cluster-1", "name": "Production"},
                "infobases": [{"id": "server-base", "name": "Server Base"}],
                "sessions": [],
            }],
        }])
        agent_bases = _client_agent_bases([{
            "id": "agent-01",
            "name": "Workstation 01",
            "hostname": "PC-01",
            "online": True,
            "bases": [{"base_id": "file-base", "name": "File Base", "path": "C:/1C/FileBase"}],
            "sessions": [{
                "session_id": "local-1",
                "base_id": "file-base",
                "base_name": "File Base",
                "user_name": "User",
                "application": "Тонкий клиент",
            }],
        }, {
            "id": "agent-02",
            "name": "Offline workstation",
            "hostname": "PC-02",
            "online": False,
            "bases": [{"base_id": "stale-base", "name": "Stale Base", "path": "C:/1C/Stale"}],
            "sessions": [{"session_id": "stale-session", "base_id": "stale-base", "user_name": "Old User"}],
        }])
        company = Company(
            id=2,
            name="Mixed sources",
            session_limit=2,
            bases=(
                AssignedInfobase("node-01::127.0.0.1:1545", "cluster-1", "server-base", "Server Base", source_type="server_node", source_id="node-01"),
                AssignedInfobase("agent::agent-01", "", "file-base", "File Base", source_type="client_agent", source_id="agent-01", base_path="C:/1C/FileBase"),
            ),
        )

        views = _company_views((company,), [*server_bases, *agent_bases])
        stale = next(base for base in agent_bases if base["source_id"] == "agent-02")

        self.assertEqual(len(views[0]["sessions"]), 1)
        self.assertEqual(views[0]["sessions"][0]["target_id"], "agent-01")
        self.assertEqual(views[0]["server_node_count"], 1)
        self.assertEqual(views[0]["client_agent_count"], 1)
        self.assertFalse(stale["online"])
        self.assertEqual(stale["sessions"], [])
        self.assertEqual(stale["session_count"], 0)

    def test_central_dashboard_does_not_double_count_node_report_after_global_assignment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "center.db"
            companies = CompanyStore(database)
            nodes = NodeStore(database)
            agents = AgentStore(database)
            node_id, _token = nodes.register({"node_id": "node-01", "name": "Server Node 01", "hostname": "server-01"})
            nodes.heartbeat(node_id, {"snapshot": {
                "servers": [{
                    "server_name": "RAS",
                    "endpoint": "127.0.0.1:1545",
                    "clusters": [{
                        "cluster": {"id": "cluster-1", "name": "Production"},
                        "infobases": [{"id": "base-1", "name": "Base 1"}],
                        "sessions": [{
                            "id": "session-1", "infobase_id": "base-1", "infobase_name": "Base 1",
                            "user_name": "Alice", "app_id": "1CV8C", "started_at": "2026-11-05T08:00:00+00:00",
                        }],
                    }],
                }],
                "reported_companies": [{
                    "company_id": 5, "company_name": "Local Company", "session_limit": 5,
                    "bases": [{
                        "server_endpoint": "127.0.0.1:1545", "cluster_id": "cluster-1",
                        "infobase_id": "base-1", "infobase_name": "Base 1",
                    }],
                }],
            }}, "127.0.0.1")
            companies.create_company(
                "Global Company",
                bases=(AssignedInfobase(
                    "node-01::127.0.0.1:1545", "cluster-1", "base-1", "Base 1",
                    source_type="server_node", source_id="node-01",
                ),),
            )
            monitor = DistributedMonitor(nodes, companies, agents)
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
                monitor=monitor,
                nodes=nodes,
                agents=agents,
                companies=companies,
                company_management_mode="central",
            )))

            data = dashboard_data(request, ClusterCredentials("center-admin", "secret"))

            self.assertEqual([company["name"] for company in data["companies"]], ["Global Company"])
            self.assertEqual(data["total_user_sessions"], 1)
            self.assertEqual(data["assigned_user_sessions"], 1)

            snapshot = nodes.get_node(node_id)["snapshot"]
            nodes.heartbeat(node_id, {"snapshot": snapshot, "error": "RAS snapshot is stale"}, "127.0.0.1")
            degraded = dashboard_data(request, ClusterCredentials("center-admin", "secret"))

            self.assertEqual(degraded["available_bases"][0]["source_status"], "DEGRADED")
            self.assertEqual(degraded["available_bases"][0]["sessions"], [])
            self.assertEqual(degraded["total_user_sessions"], 0)
            self.assertEqual(degraded["all_sessions"], [])


if __name__ == "__main__":
    unittest.main()
