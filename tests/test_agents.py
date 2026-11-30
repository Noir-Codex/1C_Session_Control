import tempfile
import unittest
from pathlib import Path

from control_center.agents.store import AgentStore, AgentStoreError


class AgentStoreTests(unittest.TestCase):
    def test_register_heartbeat_settings_and_commands(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = AgentStore(Path(directory) / "agents.db", offline_seconds=60)
            identity = {
                "agent_id": "agent-1",
                "name": "PC-01",
                "hostname": "PC-01",
                "ip_address": "10.0.0.5",
                "os_type": "windows",
                "os_version": "Windows 11",
                "architecture": "AMD64",
                "agent_version": "1.0.0",
                "capabilities": {"session_monitoring": True},
            }
            agent_id, token = store.register(identity)
            self.assertEqual(agent_id, "agent-1")
            self.assertTrue(store.authenticate(agent_id, token))
            self.assertFalse(store.authenticate(agent_id, "wrong"))
            # Re-registration with a newly accepted code rotates the token
            # (reinstall or lost registration response) instead of failing.
            same_id, rotated = store.register(identity)
            self.assertEqual(same_id, agent_id)
            self.assertNotEqual(rotated, token)
            self.assertFalse(store.authenticate(agent_id, token))
            self.assertTrue(store.authenticate(agent_id, rotated))
            token = rotated
            with self.assertRaises(AgentStoreError):
                store.register({**identity, "agent_id": "bad/id"})

            store.update_settings(agent_id, 7, True, 2, "Service\nAdmin")
            policy = store.heartbeat(agent_id, {
                "agent_version": "1.0.0",
                "bases": [{"base_id": "base", "name": "Бухгалтерия", "path": "C:/Base"}],
                "sessions": [{
                    "session_id": "process:42", "base_id": "base", "base_name": "Бухгалтерия",
                    "user_name": "Ivan", "application": "Тонкий клиент", "process_id": 42,
                }],
            }, "10.0.0.5")

            self.assertEqual(policy["company_id"], 7)
            self.assertEqual(policy["limit"], 2)
            self.assertEqual(policy["excluded_users"], ["Service", "Admin"])
            self.assertEqual(policy["commands"][0]["type"], "apply_settings")
            command_id = policy["commands"][0]["id"]
            store.acknowledge(agent_id, command_id, True, "Настройки применены")
            agent = store.get_agent(agent_id)
            self.assertIsNotNone(agent)
            self.assertEqual(agent["base_count"], 1)
            self.assertEqual(agent["session_count"], 1)
            self.assertEqual(agent["commands"][0]["status"], "completed")
            self.assertEqual(store.count_company_sessions(7), 1)
            self.assertEqual(store.count_company_sessions(7, exclude_agent_id="agent-1"), 0)


if __name__ == "__main__":
    unittest.main()
