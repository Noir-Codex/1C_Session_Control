from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException

from control_center.agents.store import AgentStore
from control_center.api.agents import register_agent
from control_center.events import EventStore
from control_center.registration import RegistrationCodeStore
from shared import PROTOCOL_VERSION


class JsonRequest:
    def __init__(self, app: SimpleNamespace, payload: dict[str, object]) -> None:
        self.app = app
        self.payload = payload

    async def json(self) -> dict[str, object]:
        return dict(self.payload)


class ClientAgentRegistrationApiTests(unittest.TestCase):
    def test_one_time_invitation_is_consumed_by_registration_api(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "control-center.db"
            app = SimpleNamespace(state=SimpleNamespace(
                registration_codes=RegistrationCodeStore(database),
                agents=AgentStore(database),
                events=EventStore(database),
                settings=SimpleNamespace(agent_registration_token="legacy-static-token"),
            ))
            _code_id, code, _expires_at = app.state.registration_codes.create("client_agent")
            payload: dict[str, object] = {
                "protocol_version": PROTOCOL_VERSION,
                "registration_token": code,
                "agent_id": "agent-one-time",
                "name": "Invitation Agent",
                "hostname": "WORKSTATION-01",
            }

            result = asyncio.run(register_agent(JsonRequest(app, payload)))
            self.assertEqual(result["protocol_version"], PROTOCOL_VERSION)
            self.assertEqual(result["agent_id"], "agent-one-time")
            self.assertTrue(app.state.agents.authenticate("agent-one-time", result["agent_token"]))
            self.assertEqual(len(app.state.events.list_events({"event_type": "registration"})), 1)

            with self.assertRaises(HTTPException) as caught:
                asyncio.run(register_agent(JsonRequest(app, payload)))
            self.assertEqual(caught.exception.status_code, 403)

    def test_disabled_or_unknown_invitation_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "control-center.db"
            codes = RegistrationCodeStore(database)
            app = SimpleNamespace(state=SimpleNamespace(
                registration_codes=codes,
                agents=AgentStore(database),
                events=EventStore(database),
                settings=SimpleNamespace(agent_registration_token=""),
            ))
            code_id, code, _expires_at = codes.create("client_agent")
            self.assertTrue(codes.cancel(code_id))
            request = JsonRequest(app, {
                "protocol_version": PROTOCOL_VERSION,
                "registration_token": code,
                "agent_id": "agent-canceled",
                "hostname": "WORKSTATION-02",
            })

            with self.assertRaises(HTTPException) as caught:
                asyncio.run(register_agent(request))
            self.assertEqual(caught.exception.status_code, 403)
            self.assertIsNone(app.state.agents.get_agent("agent-canceled"))


if __name__ == "__main__":
    unittest.main()
