from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from control_center.agents.store import AgentStore, AgentStoreError
from control_center.nodes.store import NodeStore, NodeStoreError


class ControlCenterLifecycleTests(unittest.TestCase):
    def test_commands_are_targeted_and_component_lifecycle_is_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "control-center.db"
            nodes = NodeStore(database)
            agents = AgentStore(database)

            node_id, _node_token = nodes.register({
                "node_id": "node-1", "name": "Node 1", "hostname": "node-host"
            })
            other_node_id, _other_node_token = nodes.register({
                "node_id": "node-2", "name": "Node 2", "hostname": "other-host"
            })
            agent_id, _agent_token = agents.register({
                "agent_id": "agent-1", "name": "Agent 1", "hostname": "agent-host"
            })
            other_agent_id, _other_agent_token = agents.register({
                "agent_id": "agent-2", "name": "Agent 2", "hostname": "other-agent-host"
            })
            self.assertEqual(nodes.get_node(node_id)["state"], "CONNECTING")
            self.assertFalse(nodes.get_node(node_id)["online"])
            self.assertEqual(agents.get_agent(agent_id)["state"], "CONNECTING")
            self.assertFalse(agents.get_agent(agent_id)["online"])

            node_command = nodes.queue_command(node_id, "refresh_state")
            with self.assertRaises(NodeStoreError):
                nodes.acknowledge(other_node_id, node_command, True, "wrong node")
            with self.assertRaises(NodeStoreError):
                nodes.acknowledge(node_id, node_command, True, "not delivered")
            delivered = nodes.heartbeat(node_id, {"snapshot": {}}, "127.0.0.1")
            self.assertEqual([item["id"] for item in delivered], [node_command])
            self.assertEqual(nodes.get_node(node_id)["state"], "ONLINE")
            nodes.acknowledge(node_id, node_command, True, "refreshed")
            with self.assertRaises(NodeStoreError):
                nodes.acknowledge(node_id, node_command, True, "duplicate")

            agent_command = agents.queue_command(agent_id, "refresh_state")
            with self.assertRaises(AgentStoreError):
                agents.acknowledge(other_agent_id, agent_command, True, "wrong agent")
            with self.assertRaises(AgentStoreError):
                agents.acknowledge(agent_id, agent_command, True, "not delivered")
            policy = agents.heartbeat(agent_id, {}, "127.0.0.1")
            self.assertEqual([item["id"] for item in policy["commands"]], [agent_command])
            self.assertEqual(agents.get_agent(agent_id)["state"], "ONLINE")
            agents.acknowledge(agent_id, agent_command, True, "refreshed")
            with self.assertRaises(AgentStoreError):
                agents.acknowledge(agent_id, agent_command, True, "duplicate")

            pending_node_command = nodes.queue_command(node_id, "refresh_state")
            pending_agent_command = agents.queue_command(agent_id, "refresh_state")
            nodes.set_enabled(node_id, False)
            agents.set_enabled(agent_id, False)
            self.assertEqual(nodes.heartbeat(node_id, {"snapshot": {}}, "127.0.0.1"), [])
            disabled_agent_policy = agents.heartbeat(agent_id, {}, "127.0.0.1")
            self.assertFalse(disabled_agent_policy["_enabled"])
            self.assertEqual(disabled_agent_policy["commands"], [])
            self.assertEqual(nodes.get_node(node_id)["state"], "DISABLED")
            self.assertFalse(nodes.get_node(node_id)["online"])
            self.assertEqual(agents.get_agent(agent_id)["state"], "DISABLED")
            self.assertFalse(agents.get_agent(agent_id)["online"])
            self.assertEqual(nodes.get_node(node_id)["commands"][0]["status"], "failed")
            self.assertEqual(agents.get_agent(agent_id)["commands"][0]["status"], "failed")
            with self.assertRaises(NodeStoreError):
                nodes.queue_command(node_id, "refresh_state")
            with self.assertRaises(AgentStoreError):
                agents.queue_command(agent_id, "refresh_state")
            with self.assertRaises(NodeStoreError):
                nodes.acknowledge(node_id, pending_node_command, True, "late")
            with self.assertRaises(AgentStoreError):
                agents.acknowledge(agent_id, pending_agent_command, True, "late")

            nodes.set_enabled(node_id, True)
            agents.set_enabled(agent_id, True)
            self.assertTrue(nodes.queue_command(node_id, "refresh_state") > 0)
            self.assertTrue(agents.queue_command(agent_id, "refresh_state") > 0)

            nodes.deregister(node_id)
            agents.deregister(agent_id)
            self.assertIsNone(nodes.get_node(node_id))
            self.assertIsNone(agents.get_agent(agent_id))
            with self.assertRaises(NodeStoreError):
                nodes.deregister(node_id)
            with self.assertRaises(AgentStoreError):
                agents.deregister(agent_id)


if __name__ == "__main__":
    unittest.main()
