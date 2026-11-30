from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from control_center.monitor import DistributedMonitor
from shared.company_store import AssignedInfobase, CompanyStore


class SnapshotNodeStore:
    def __init__(self, nodes: list[dict[str, Any]]) -> None:
        self.nodes = nodes

    def list_nodes(self) -> list[dict[str, Any]]:
        return self.nodes


class SnapshotAgentStore:
    def __init__(self, agents: list[dict[str, Any]]) -> None:
        self.agents = agents

    def list_agents(self) -> list[dict[str, Any]]:
        return self.agents


class AggregateSourcePolicyTests(unittest.TestCase):
    def _create_monitor(
        self,
        database: Path,
        session_counts: dict[str, int],
        *,
        limit: int,
    ) -> tuple[DistributedMonitor, int, list[str]]:
        node_ids = ["node-a", "node-b"]
        agent_ids = ["agent-a", "agent-b"]
        bases: list[AssignedInfobase] = []
        nodes: list[dict[str, Any]] = []
        agents: list[dict[str, Any]] = []

        for node_id in node_ids:
            base_id = f"base-{node_id}"
            cluster_id = f"cluster-{node_id}"
            bases.append(AssignedInfobase(
                f"{node_id}::127.0.0.1:1545",
                cluster_id,
                base_id,
                f"Server base {node_id}",
                source_type="server_node",
                source_id=node_id,
            ))
            sessions = [{
                "id": f"{node_id}-session-{index}",
                "infobase_id": base_id,
                "user_name": f"Node User {node_id} {index}",
                "app_id": "1cv8c",
                "started_at": f"2026-11-05T10:{index * 2:02}:00+00:00",
            } for index in range(session_counts.get(f"node:{node_id}", 0))]
            nodes.append({
                "id": node_id,
                "online": True,
                "snapshot": {"servers": [{
                    "endpoint": "127.0.0.1:1545",
                    "clusters": [{"cluster": {"id": cluster_id}, "sessions": sessions}],
                }]},
            })

        for agent_id in agent_ids:
            base_id = f"base-{agent_id}"
            bases.append(AssignedInfobase(
                f"agent::{agent_id}", "", base_id, f"File base {agent_id}",
                source_type="client_agent", source_id=agent_id, base_path=f"C:/Bases/{agent_id}",
            ))
            sessions = [{
                "session_id": f"{agent_id}-session-{index}",
                "base_id": base_id,
                "base_name": base_id,
                "user_name": f"Agent User {agent_id} {index}",
                "started_at": f"2026-11-05T10:{index * 2 + 1:02}:00+00:00",
            } for index in range(session_counts.get(f"agent:{agent_id}", 0))]
            agents.append({"id": agent_id, "online": True, "sessions": sessions})

        companies = CompanyStore(database)
        company_id = companies.create_company(
            "Aggregate",
            bases=bases,
            session_limit=limit,
            mode="enforce",
        )
        monitor = DistributedMonitor(
            SnapshotNodeStore(nodes),
            companies,
            SnapshotAgentStore(agents),
        )
        source_ids = [*(f"node:{item}" for item in node_ids), *(f"agent:{item}" for item in agent_ids)]
        return monitor, company_id, source_ids

    def _quota(self, monitor: DistributedMonitor, source_id: str) -> dict[str, Any]:
        kind, identifier = source_id.split(":", 1)
        if kind == "node":
            return next(
                item for item in monitor.policies_for_node(identifier)
                if item["company_name"] == "Aggregate"
            )
        return next(
            item for item in monitor.agent_policy(identifier)["companies"]
            if item["company_name"] == "Aggregate"
        )

    def test_empty_finite_company_gets_allocated_capacity_across_node_and_agent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            monitor, _company_id, sources = self._create_monitor(
                Path(directory) / "policy.db", {}, limit=5
            )
            quotas = {source: self._quota(monitor, source)["limit"] for source in sources}

            self.assertEqual(sum(quotas.values()), 5)
            self.assertTrue(all(value > 0 for value in quotas.values()))
            self.assertTrue(all(self._quota(monitor, source)["limit_active"] for source in sources))

    def test_mixed_source_quotas_preserve_current_usage_and_sum_to_company_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            counts = {"node:node-a": 2, "agent:agent-a": 1}
            monitor, _company_id, sources = self._create_monitor(
                Path(directory) / "policy.db", counts, limit=5
            )
            quotas = {source: self._quota(monitor, source)["limit"] for source in sources}

            self.assertEqual(sum(quotas.values()), 5)
            for source, counted in counts.items():
                self.assertGreaterEqual(quotas[source], counted)
            self.assertEqual(quotas["node:node-b"], 1)

    def test_over_limit_policy_allocates_exact_total_and_active_zero_share_means_zero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            counts = {"node:node-a": 2, "agent:agent-a": 1}
            monitor, _company_id, sources = self._create_monitor(
                Path(directory) / "policy.db", counts, limit=2
            )
            quotas = {source: self._quota(monitor, source) for source in sources}

            self.assertEqual(sum(item["limit"] for item in quotas.values()), 2)
            self.assertEqual(quotas["node:node-a"]["limit"], 1)
            self.assertEqual(quotas["agent:agent-a"]["limit"], 1)
            zero_share = quotas["agent:agent-b"]
            self.assertTrue(zero_share["control_enabled"])
            self.assertTrue(zero_share["limit_active"])
            self.assertEqual(zero_share["limit"], 0)

    def test_zero_company_limit_is_inactive_unlimited_policy_for_both_source_types(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            monitor, _company_id, sources = self._create_monitor(
                Path(directory) / "policy.db", {}, limit=0
            )

            for source in sources:
                policy = self._quota(monitor, source)
                self.assertFalse(policy["control_enabled"])
                self.assertFalse(policy["limit_active"])
                self.assertEqual(policy["limit"], 0)


if __name__ == "__main__":
    unittest.main()
