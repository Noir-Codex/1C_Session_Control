from __future__ import annotations

import unittest

from control_center.ui.routes import templates


class ControlCenterOverviewUiTests(unittest.TestCase):
    def test_overview_shows_non_user_and_offline_kpis_and_mixed_source_counts(self) -> None:
        html = templates.env.get_template("overview.html").render(
            active_page="overview",
            app_role="control_center",
            available_bases=[{}, {}],
            server_nodes=[{"online": True}, {"online": False}],
            client_agents=[{"online": True}],
            companies=[{
                "id": 7,
                "name": "Mixed Company",
                "source_server_name": "Coordinator",
                "bases": [{}, {}],
                "server_node_count": 1,
                "client_agent_count": 1,
                "user_session_count": 1,
                "session_limit": 5,
                "remaining_sessions": 4,
                "usage_percent": 20,
                "enforcement_enabled": True,
                "status_key": "success",
                "status_label": "Норма",
            }],
            total_user_sessions=1,
            total_ignored_sessions=3,
            total_free_sessions=4,
            offline_node_count=1,
            problem_count=1,
            last_updated="",
            errors=[],
            cluster_user="qa-admin",
            api_status="ONLINE",
            product_version="1.0.0",
            notification_count=0,
            page_title="Общий обзор",
            page_description="Тест",
        )

        self.assertIn("Технические и исключённые сеансы", html)
        self.assertIn('<strong data-kpi="ignored-sessions">3</strong>', html)
        self.assertIn('<strong data-kpi="offline-nodes">1</strong>', html)
        self.assertIn("<th class=\"number\">Server Node</th>", html)
        self.assertIn("<th class=\"number\">Client Agent</th>", html)
        self.assertIn('<td class="number" data-company-server-nodes>1</td>', html)
        self.assertIn('<td class="number" data-company-client-agents>1</td>', html)

    def test_connecting_agent_detail_renders_targeted_restart_action(self) -> None:
        html = templates.env.get_template("agent_detail.html").render(
            active_page="agents",
            app_role="control_center",
            available_bases=[],
            server_nodes=[],
            client_agents=[],
            agent={
                "id": "qa-agent-1",
                "state": "CONNECTING",
                "online": False,
                "name": "QA Agent",
                "hostname": "QA-PC",
                "os_type": "Windows",
                "os_version": "QA",
                "architecture": "AMD64",
                "agent_version": "1.0.0",
                "status": "Подключение",
                "ip_address": "127.0.0.1",
                "company_name": "Не назначена",
                "base_count": 0,
                "session_count": 0,
                "registered_at": "2026-11-05T00:00:00+00:00",
                "last_seen": "2026-11-05T00:00:00+00:00",
                "enabled": True,
                "bases": [],
                "sessions": [],
                "commands": [],
                "company_id": None,
                "local_limit": 0,
                "control_enabled": False,
                "excluded_users": (),
            },
            companies_list=[],
            last_updated="",
            errors=[],
            cluster_user="qa-admin",
            api_status="ONLINE",
            product_version="1.0.0",
            notification_count=0,
            page_title="QA Agent",
            page_description="Тест",
        )

        self.assertIn("Перезапустить мониторинг", html)
        self.assertIn('action="/agents/qa-agent-1/commands"', html)
        self.assertIn('name="command_type" value="restart_monitoring"', html)
        self.assertIn('name="target_id" value="qa-agent-1"', html)


if __name__ == "__main__":
    unittest.main()
