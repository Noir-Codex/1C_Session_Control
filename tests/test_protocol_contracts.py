from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone

from pydantic import ValidationError

from shared import PROTOCOL_VERSION
from shared.protocol import (
    CommandRequest,
    CommandResult,
    CommandStatus,
    CommandType,
    CompanyBasesUpdatePayload,
    CompanyControlUpdatePayload,
    CompanyDetailsUpdatePayload,
    ComponentState,
    ComponentEvent,
    ComponentEventType,
    EventLevel,
    HeartbeatEventExtension,
    InfobaseSnapshot,
    InfobaseType,
    ProtocolEnvelope,
    SessionSnapshot,
)


class ProtocolContractTests(unittest.TestCase):
    def test_component_events_are_bounded_utc_and_retry_stable(self) -> None:
        event = ComponentEvent(
            event_id="event-unique-01",
            event_type=ComponentEventType.LIMIT_REACHED,
            occurred_at=datetime(2026, 11, 5, 11, 0, tzinfo=timezone(timedelta(hours=3))),
            level=EventLevel.WARNING,
            company_id="17",
            company_name="БАМ",
            user_name="Иванов",
            object_type="session",
            object_id="process:712:1730800000000000",
            result="terminated",
            description="Превышен лимит сеансов",
        )
        serialized = json.loads(event.model_dump_json())
        self.assertEqual(serialized["event_id"], "event-unique-01")
        self.assertEqual(serialized["event_type"], "limit_reached")
        self.assertEqual(serialized["level"], "WARNING")
        serialized_time = datetime.fromisoformat(serialized["occurred_at"].replace("Z", "+00:00"))
        self.assertEqual(serialized_time.utcoffset(), timedelta(0))
        self.assertEqual(event.model_dump_json(), event.model_dump_json())

    def test_heartbeat_event_extension_is_additive_and_bounded(self) -> None:
        legacy_payload = HeartbeatEventExtension(
            protocol_version=PROTOCOL_VERSION,
            agent_id="agent-01",
            sessions=[],
        )
        self.assertEqual(legacy_payload.events, [])
        self.assertEqual(json.loads(legacy_payload.model_dump_json())["agent_id"], "agent-01")

        one_event_payload = HeartbeatEventExtension(
            protocol_version=PROTOCOL_VERSION,
            node_id="node-01",
            events=[{
                "event_id": "evt-1",
                "event_type": "session_started",
                "occurred_at": "2026-11-05T08:00:00Z",
            }],
        )
        self.assertEqual(one_event_payload.events[0].event_type, ComponentEventType.SESSION_STARTED)
        self.assertEqual(json.loads(one_event_payload.model_dump_json())["events"][0]["event_id"], "evt-1")

        with self.assertRaises(ValidationError):
            HeartbeatEventExtension(
                protocol_version=PROTOCOL_VERSION,
                events=[{
                    "event_id": "evt-1",
                    "event_type": "session_started",
                    "occurred_at": "2026-11-05T08:00:00Z",
                }] * 101,
            )

    def test_component_events_reject_bad_ids_types_times_and_extra_fields(self) -> None:
        base = {
            "event_id": "evt-1",
            "event_type": "refusal",
            "occurred_at": "2026-11-05T08:00:00Z",
        }
        for changes in (
            {"event_id": " "},
            {"event_id": "x" * 129},
            {"event_type": "unknown"},
            {"occurred_at": datetime(2026, 11, 5, 8, 0)},
            {"description": "x" * 2001},
            {"unexpected": "field"},
            {"company_id": 17},
        ):
            with self.subTest(changes=tuple(changes)):
                with self.assertRaises(ValidationError):
                    ComponentEvent(**(base | changes))

    def test_component_states_and_snapshots_validate_and_serialize(self) -> None:
        self.assertEqual(
            {state.value for state in ComponentState},
            {"ONLINE", "OFFLINE", "DEGRADED", "ERROR", "CONNECTING", "DISABLED", "DETACHED"},
        )

        session = SessionSnapshot(
            source_id="node-01",
            base_id="base-17",
            session_id="session-9",
            user_name="Иванов",
            app_id="1CV8C",
            started_at="2026-11-05T08:00:00+00:00",
        )
        self.assertEqual(session.stable_identity, ("node-01", "base-17", "session-9"))
        self.assertEqual(json.loads(session.model_dump_json())["session_id"], "session-9")

        base = InfobaseSnapshot(
            source_id="agent-01",
            base_id="filebase-17",
            name="Бухгалтерия",
            kind=InfobaseType.FILE,
            status=ComponentState.DEGRADED,
            path="C:/1C/Buh",
        )
        serialized = json.loads(base.model_dump_json())
        self.assertEqual(base.stable_identity, ("agent-01", "filebase-17"))
        self.assertEqual(serialized["kind"], "file")
        self.assertEqual(serialized["status"], "DEGRADED")

    def test_snapshots_reject_missing_stable_ids_and_unknown_states(self) -> None:
        with self.assertRaises(ValidationError):
            SessionSnapshot(source_id="node-01", base_id="base-17", session_id=" ")

        with self.assertRaises(ValidationError):
            InfobaseSnapshot(
                source_id="node-01",
                base_id="base-17",
                name="База",
                kind="server",
                status="UNKNOWN",
            )

    def test_protocol_envelope_defaults_to_and_rejects_other_versions(self) -> None:
        self.assertEqual(ProtocolEnvelope().protocol_version, PROTOCOL_VERSION)

        with self.assertRaises(ValidationError):
            ProtocolEnvelope(protocol_version=PROTOCOL_VERSION + 1)

    def test_command_envelopes_serialize_reason_and_correlate_to_target(self) -> None:
        created_at = datetime(2026, 11, 5, 8, 0, tzinfo=timezone.utc)
        request = CommandRequest(
            command_id=42,
            target_id="node-01",
            command_type=CommandType.TERMINATE_SESSION,
            created_at=created_at,
            payload={"base_id": "base-17", "session_id": "session-9"},
            reason="Закрытие по запросу администратора",
        )
        payload = json.loads(request.model_dump_json())
        self.assertEqual(payload["protocol_version"], PROTOCOL_VERSION)
        self.assertEqual(payload["command_id"], 42)
        self.assertEqual(payload["target_id"], "node-01")
        self.assertEqual(payload["command_type"], "terminate_session")
        self.assertEqual(payload["reason"], "Закрытие по запросу администратора")

        result = CommandResult(
            command_id=42,
            target_id="node-01",
            command_type=CommandType.TERMINATE_SESSION,
            created_at=created_at,
            status=CommandStatus.COMPLETED,
            result="Сеанс завершён",
            completed_at=datetime(2026, 11, 5, 8, 1, tzinfo=timezone.utc),
        )
        self.assertTrue(result.correlates_to(request))
        self.assertEqual(json.loads(result.model_dump_json())["status"], "completed")

        wrong_target = CommandResult(
            command_id=42,
            target_id="node-02",
            command_type=CommandType.TERMINATE_SESSION,
            created_at=created_at,
            status=CommandStatus.COMPLETED,
        )
        wrong_command = CommandResult(
            command_id=43,
            target_id="node-01",
            command_type=CommandType.TERMINATE_SESSION,
            created_at=created_at,
            status=CommandStatus.COMPLETED,
        )
        self.assertFalse(wrong_target.correlates_to(request))
        self.assertFalse(wrong_command.correlates_to(request))

    def test_commands_reject_unknown_type_unscoped_reason_and_nonterminal_result(self) -> None:
        created_at = datetime(2026, 11, 5, 8, 0, tzinfo=timezone.utc)
        common = {
            "command_id": "cmd-1",
            "target_id": "agent-01",
            "created_at": created_at,
        }
        with self.assertRaises(ValidationError):
            CommandRequest(**common, command_type="unknown")

        with self.assertRaises(ValidationError):
            CommandRequest(
                **common,
                command_type=CommandType.REFRESH_STATE,
                reason="Причина для неподходящей команды",
            )

        with self.assertRaises(ValidationError):
            CommandResult(
                **common,
                command_type=CommandType.REFRESH_STATE,
                status=CommandStatus.PENDING,
            )

    def test_update_company_command_validates_and_serializes_each_edit_section(self) -> None:
        created_at = datetime(2026, 11, 9, 8, 0, tzinfo=timezone.utc)
        payloads = (
            {
                "company_id": 17,
                "section": "details",
                "name": "Бам",
                "description": "Основная компания",
            },
            {
                "company_id": 17,
                "section": "control",
                "session_limit": 25,
                "mode": "enforce",
                "offline_policy": "reserve",
                "reservation_seconds": 600,
                "excluded_users": ["Тестовый пользователь"],
            },
            {
                "company_id": 17,
                "section": "bases",
                "bases": [{
                    "endpoint": "127.0.0.1:1545",
                    "cluster_id": "cluster-1",
                    "infobase_id": "base-1",
                    "infobase_name": "Бухгалтерия",
                }],
            },
        )
        payload_models = (
            CompanyDetailsUpdatePayload,
            CompanyControlUpdatePayload,
            CompanyBasesUpdatePayload,
        )
        for payload, payload_model in zip(payloads, payload_models):
            with self.subTest(section=payload["section"]):
                request = CommandRequest(
                    command_id=43,
                    target_id="node-01",
                    command_type=CommandType.UPDATE_COMPANY,
                    created_at=created_at,
                    payload=payload,
                )
                serialized = json.loads(request.model_dump_json())
                self.assertEqual(serialized["command_type"], "update_company")
                self.assertEqual(serialized["target_id"], "node-01")
                self.assertEqual(serialized["payload"], payload)
                self.assertIsInstance(payload_model.model_validate(serialized["payload"]), payload_model)

    def test_update_company_payload_rejects_invalid_identity_values_and_sections(self) -> None:
        created_at = datetime(2026, 11, 9, 8, 0, tzinfo=timezone.utc)
        common = {
            "command_id": "cmd-update-company",
            "target_id": "node-01",
            "command_type": CommandType.UPDATE_COMPANY,
            "created_at": created_at,
        }
        valid_details = {
            "company_id": 17,
            "section": "details",
            "name": "Бам",
            "description": "",
        }
        invalid_payloads = (
            valid_details | {"company_id": 0},
            valid_details | {"company_id": 9_223_372_036_854_775_808},
            valid_details | {"company_id": "17"},
            valid_details | {"section": "unknown"},
            valid_details | {"unexpected": "field"},
            valid_details | {"name": ""},
            valid_details | {"description": "x" * 1001},
            {
                "company_id": 17,
                "section": "control",
                "session_limit": -1,
                "mode": "enforce",
                "offline_policy": "reserve",
                "reservation_seconds": 10,
                "excluded_users": [],
            },
            {
                "company_id": 17,
                "section": "control",
                "session_limit": 10,
                "mode": "unknown",
                "offline_policy": "reserve",
                "reservation_seconds": 10,
                "excluded_users": [],
            },
            {
                "company_id": 17,
                "section": "bases",
                "bases": [{"cluster_id": "cluster-1", "infobase_id": "base-1", "infobase_name": "База"}],
            },
            {"company_id": 17, "section": "bases", "bases": []},
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(ValidationError):
                    CommandRequest(**common, payload=payload)

    def test_update_company_payload_rejects_duplicate_and_unbounded_base_lists(self) -> None:
        created_at = datetime(2026, 11, 9, 8, 0, tzinfo=timezone.utc)
        base = {
            "endpoint": "127.0.0.1:1545",
            "cluster_id": "cluster-1",
            "infobase_id": "base-1",
            "infobase_name": "Бухгалтерия",
        }
        common = {
            "command_id": 44,
            "target_id": "node-01",
            "command_type": CommandType.UPDATE_COMPANY,
            "created_at": created_at,
        }
        for bases in ([base, base], [base] * 501):
            with self.subTest(base_count=len(bases)):
                with self.assertRaises(ValidationError):
                    CommandRequest(
                        **common,
                        payload={"company_id": 17, "section": "bases", "bases": bases},
                    )


if __name__ == "__main__":
    unittest.main()
