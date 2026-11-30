from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from client_agent import VERSION
from client_agent.communication.client import AgentApiClient, AgentApiError
from client_agent.ipc import consume_service_sync
from client_agent.platform.base import PlatformServices
from client_agent.storage.config import (
    AgentConfig,
    load_json,
    restrict_windows_private_file,
    save_json,
    save_private_json,
)
from shared import PROTOCOL_VERSION

log = logging.getLogger("agent")
MAX_EVENT_OUTBOX = 1000
MAX_EVENT_BATCH = 100
MAX_EVENT_DEDUPE_KEYS = 10000


class AgentRuntime:
    def __init__(self, platform: PlatformServices, config_path: Path, *, service_mode: bool = False) -> None:
        self.platform = platform
        self.config_path = config_path
        self.service_mode = service_mode
        if service_mode and os.name == "nt" and config_path.is_file():
            restrict_windows_private_file(config_path)
        self.config = AgentConfig.load(config_path)
        data_dir = platform.paths.data_dir()
        self.policy_path = data_dir / "policy.json"
        self.status_path = data_dir / "status.json"
        self.snapshot_path = data_dir / "snapshot.json"
        self.online_snapshot_path = data_dir / "online-snapshot.json"
        self.event_state_path = data_dir / "event-outbox.json"
        if service_mode and os.name == "nt":
            for private_path in (
                self.policy_path,
                self.snapshot_path,
                self.online_snapshot_path,
                self.event_state_path,
            ):
                if private_path.is_file():
                    restrict_windows_private_file(private_path)
        self.policy: dict[str, Any] = load_json(self.policy_path, {
            "company_id": None, "control_enabled": False, "limit": 0, "excluded_users": [],
        })
        self.stop_event = threading.Event()
        self.refresh_event = threading.Event()
        self._sync_lock = threading.Lock()
        self._sync_requested = False
        self._last_heartbeat = 0.0
        self._network_attempted = False
        self._last_online = False
        self._last_error = ""
        self._last_sync = str(load_json(self.status_path, {}).get("last_sync", ""))
        cached_online_snapshot = load_json(self.online_snapshot_path, {})
        self._has_online_baseline = (
            self.online_snapshot_path.is_file()
            and isinstance(cached_online_snapshot, dict)
            and isinstance(cached_online_snapshot.get("sessions"), list)
        )
        self._last_online_sessions: list[dict[str, Any]] = (
            cached_online_snapshot.get("sessions", [])
            if isinstance(cached_online_snapshot, dict)
            and isinstance(cached_online_snapshot.get("sessions", []), list)
            else []
        )
        self._last_snapshot: dict[str, Any] = load_json(self.snapshot_path, {
            "bases": [], "sessions": [], "captured_at": "", "system": {},
        })
        self._last_local_scan = str(self._last_snapshot.get("captured_at", ""))
        self.service_running: bool | None = True if service_mode else None
        event_state = load_json(self.event_state_path, {})
        self._event_lock = threading.RLock()
        loaded_outbox = event_state.get("outbox", []) if isinstance(event_state, dict) else []
        self._event_outbox: list[dict[str, Any]] = [
            item for item in loaded_outbox
            if isinstance(item, dict)
            and isinstance(item.get("event"), dict)
            and isinstance(item.get("dedupe_key"), str)
            and item["event"].get("event_id")
        ][-MAX_EVENT_OUTBOX:]
        loaded_dedupe_keys = event_state.get("dedupe_keys", []) if isinstance(event_state, dict) else []
        self._event_dedupe_keys: dict[str, None] = {
            str(key): None
            for key in loaded_dedupe_keys[-MAX_EVENT_DEDUPE_KEYS:]
            if isinstance(key, str) and key
        } if isinstance(loaded_dedupe_keys, list) else {}

    def request_sync(self) -> None:
        """Ask this runtime to perform an immediate normal sync."""
        with self._sync_lock:
            self._sync_requested = True
        self.refresh_event.set()

    def set_service_running(self, running: bool) -> None:
        self.service_running = running
        status = load_json(self.status_path, {})
        status["service_running"] = running
        status["updated_at"] = datetime.now(timezone.utc).isoformat()
        save_json(self.status_path, status)

    def _reload_config(self) -> None:
        try:
            refreshed = AgentConfig.load(self.config_path)
        except Exception:
            log.exception("Не удалось перечитать настройки Client Agent")
            return
        if refreshed.agent_id != self.config.agent_id:
            log.error("Настройки с другим Agent ID проигнорированы")
            return
        self.config = refreshed

    def _identity(self) -> dict[str, Any]:
        system = self.platform.system.snapshot()
        return {
            "agent_id": self.config.agent_id,
            "name": self.config.name or system["hostname"],
            **system,
            "agent_version": VERSION,
            "capabilities": {
                "session_monitoring": True,
                "session_termination": True,
                "filebase_detection": True,
                "tray": True,
                "auto_update": False,
            },
        }

    def _register(self, client: AgentApiClient) -> None:
        if self.config.agent_token:
            return
        if not self.config.registration_token:
            raise AgentApiError("Агент не зарегистрирован: отсутствует код регистрации")
        response = client.register(self._identity(), self.config.registration_token)
        self.config.agent_token = str(response["agent_token"])
        self.config.registration_token = ""
        self.config.save(self.config_path)
        log.info("Client Agent зарегистрирован на центральном сервере")

    def collect(self) -> dict[str, Any]:
        sessions = self.platform.processes.get_1c_processes()
        roots = tuple(Path(value).expanduser() for value in self.config.base_roots)
        bases = self.platform.filebases.discover_bases(
            roots if self.config.auto_discover_bases else (), sessions
        )
        return {
            **self._identity(),
            "bases": bases,
            "sessions": sessions,
            "current_limit": self._total_limit(),
        }

    def _persist_event_state(self) -> None:
        save_private_json(self.event_state_path, {
            "outbox": self._event_outbox[-MAX_EVENT_OUTBOX:],
            "dedupe_keys": list(self._event_dedupe_keys)[-MAX_EVENT_DEDUPE_KEYS:],
        })

    def _queue_event(
        self,
        event_type: str,
        *,
        dedupe_key: str,
        level: str,
        result: str,
        description: str,
        company_id: object = None,
        company_name: str = "",
        user_name: str = "",
        object_type: str = "component",
        object_id: str | None = None,
        allow_pending: bool = False,
    ) -> bool:
        key = str(dedupe_key).strip()[:512]
        if not key:
            key = f"{event_type}:{uuid.uuid4()}"
        with self._event_lock:
            is_pending = any(item.get("dedupe_key") == key for item in self._event_outbox)
            if key in self._event_dedupe_keys or (is_pending and not allow_pending):
                return False
            event: dict[str, Any] = {
                "event_id": str(uuid.uuid4()),
                "event_type": event_type,
                "occurred_at": datetime.now(timezone.utc).isoformat(),
                "level": level,
                "object_type": str(object_type)[:80],
                "result": str(result)[:255],
                "description": str(description)[:2000],
            }
            if company_id is not None and str(company_id).strip():
                event["company_id"] = str(company_id)[:128]
            if company_name:
                event["company_name"] = str(company_name)[:255]
            if user_name:
                event["user_name"] = str(user_name)[:255]
            if object_id:
                event["object_id"] = str(object_id)[:255]
            self._event_outbox.append({"dedupe_key": key, "event": event})
            self._event_outbox = self._event_outbox[-MAX_EVENT_OUTBOX:]
            self._event_dedupe_keys[key] = None
            while len(self._event_dedupe_keys) > MAX_EVENT_DEDUPE_KEYS:
                self._event_dedupe_keys.pop(next(iter(self._event_dedupe_keys)))
            self._persist_event_state()
        return True

    def _event_batch(self) -> list[dict[str, Any]]:
        with self._event_lock:
            return [dict(item["event"]) for item in self._event_outbox[:MAX_EVENT_BATCH]]

    def _acknowledge_event_batch(self, events: list[dict[str, Any]]) -> None:
        delivered_ids = {str(event.get("event_id", "")) for event in events}
        if not delivered_ids:
            return
        with self._event_lock:
            self._event_outbox = [
                item for item in self._event_outbox
                if str(item.get("event", {}).get("event_id", "")) not in delivered_ids
            ]
            self._persist_event_state()

    def _clear_event_dedupe_prefix(self, prefix: str, keep: set[str] | None = None) -> None:
        preserved = keep or set()
        with self._event_lock:
            removed = [
                key for key in self._event_dedupe_keys
                if key.startswith(prefix) and key not in preserved
            ]
            if not removed:
                return
            for key in removed:
                del self._event_dedupe_keys[key]
            self._persist_event_state()

    @staticmethod
    def _policy_event_identity(policy: dict[str, Any]) -> str:
        company_id = str(policy.get("company_id", "")).strip()
        if company_id:
            return f"company:{company_id}"
        bases = ",".join(sorted(AgentRuntime._policy_base_ids(policy)))
        if bases:
            return "bases:" + hashlib.sha256(bases.encode("utf-8")).hexdigest()[:24]
        return "legacy"

    @staticmethod
    def _error_event_key(category: str, error: str) -> str:
        normalized = " ".join(str(error).casefold().split())[:1000]
        fingerprint = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
        return f"error:{category}:{fingerprint}"

    def _queue_error_event(self, category: str, error: str) -> None:
        clean_error = " ".join(str(error).split())[:1800] or "Неизвестная ошибка"
        self._queue_event(
            "error",
            dedupe_key=self._error_event_key(category, clean_error),
            level="ERROR",
            result=f"{category}_failed",
            description=clean_error,
            object_type="component",
            object_id=self.config.agent_id,
        )

    def _terminate_session(
        self,
        session_id: str,
        reason: str = "",
        base_id: str = "",
    ) -> str:
        try:
            fresh_snapshot = self.collect()
            sessions = fresh_snapshot.get("sessions", [])
        except Exception as exc:
            self._queue_error_event("collection", str(exc))
            raise RuntimeError("Не удалось обновить список сеансов перед завершением") from exc

        session = next((item for item in sessions if str(item.get("session_id")) == session_id), None)
        if not session or session.get("process_id") is None:
            raise RuntimeError("Сеанс не найден на этом компьютере")
        if not base_id or str(session.get("base_id", "")) != base_id:
            raise RuntimeError("Сеанс не относится к указанной файловой базе")
        self.platform.processes.terminate_process(int(session["process_id"]), dict(session))
        clean_reason = " ".join(str(reason).split())[:500]
        if clean_reason:
            log.warning("Завершён локальный сеанс %s. Причина: %s", session_id, clean_reason)
            return f"Сеанс {session_id} завершён. Причина: {clean_reason}"
        return f"Сеанс {session_id} завершён"

    def _execute_commands(self, client: AgentApiClient, commands: list[dict[str, Any]]) -> None:
        for command in commands:
            success = True
            result = "Выполнено"
            command_type = str(command.get("type", ""))
            payload = command.get("payload") if isinstance(command.get("payload"), dict) else {}
            try:
                if command_type == "terminate_session":
                    result = self._terminate_session(
                        str(payload.get("session_id", "")),
                        str(payload.get("reason", "")),
                        str(payload.get("base_id", "")),
                    )
                elif command_type == "apply_settings":
                    self.policy.update(payload)
                    save_private_json(self.policy_path, self.policy)
                    result = "Настройки применены"
                elif command_type in {"refresh_state", "restart_monitoring"}:
                    self.request_sync()
                    result = "Обновление состояния запрошено"
                elif command_type == "enable_control":
                    self.policy["control_enabled"] = True
                    save_private_json(self.policy_path, self.policy)
                elif command_type == "disable_control":
                    self.policy["control_enabled"] = False
                    save_private_json(self.policy_path, self.policy)
                else:
                    raise RuntimeError("Команда не поддерживается этой версией агента")
            except Exception as exc:
                success, result = False, str(exc)
                log.exception("Ошибка выполнения команды Client Agent")
                if command_type == "terminate_session":
                    session_id = str(payload.get("session_id", ""))
                    base_id = str(payload.get("base_id", ""))
                    policy = self._policy_for_base(base_id)
                    self._queue_event(
                        "refusal",
                        dedupe_key=f"refusal:command:{command.get('id', 'unknown')}:{session_id}",
                        level="ERROR",
                        company_id=payload.get("company_id", policy.get("company_id")),
                        company_name=str(policy.get("company_name", "")),
                        user_name=str(payload.get("user_name", "")),
                        object_type="session",
                        object_id=session_id,
                        result="failed",
                        description=f"Не удалось завершить целевой сеанс: {result}",
                    )
            try:
                client.acknowledge(self.config.agent_id, self.config.agent_token, int(command["id"]), success, result)
            except AgentApiError as exc:
                self._queue_error_event("transport", str(exc))
                log.exception("Не удалось подтвердить выполнение команды Client Agent")

    def _enforce(self, sessions: list[dict[str, Any]]) -> None:
        policies = self._effective_company_policies()
        assignments: dict[str, int] = {}
        duplicate_bases: set[str] = set()
        for index, policy in enumerate(policies):
            for base_id in self._policy_base_ids(policy):
                if base_id in assignments and assignments[base_id] != index:
                    duplicate_bases.add(base_id)
                else:
                    assignments[base_id] = index
        if duplicate_bases:
            log.error("Пропускаю лимиты для баз с несколькими назначениями: %s", ", ".join(sorted(duplicate_bases)))

        baseline_sessions = self._last_online_sessions
        baseline_keys = {
            self._session_key(item)
            for item in baseline_sessions
            if isinstance(item, dict)
        }
        last_sync = self._parse_timestamp(self._last_sync)
        active_limit_event_keys: set[str] = set()
        active_limit_threshold_event_keys: set[str] = set()
        active_refusal_event_keys: set[str] = set()

        for index, policy in enumerate(policies):
            limit = int(policy.get("limit", 0))
            mode = str(policy.get("mode", "")).strip().casefold()
            legacy = policy is self.policy
            limit_active = bool(policy.get("limit_active", limit > 0))
            restrictive_modes = {
                "restrict", "restricting", "restriction", "restrictive", "enforce", "enforcing",
                "limit", "limiting", "limit_sessions", "ограничение", "ограничивать",
            }
            # The current Control Center contract uses mode="monitor" plus
            # limit_active=true when monitoring has an explicit enforcement toggle.
            restrictive = (
                mode in restrictive_modes or (mode in {"monitor", "monitoring"} and limit_active)
                if mode
                else limit_active
            )
            # An active zero quota denies all sessions on this source. Unlimited
            # companies are sent with limit_active=False by Control Center.
            if (
                not policy.get("control_enabled")
                or not limit_active
                or limit < 0
                or not restrictive
            ):
                continue

            base_ids = self._policy_base_ids(policy)
            if not legacy and not base_ids:
                continue
            offline_policy = str(policy.get("offline_policy", "last_policy")).casefold()
            if not self._last_online:
                if offline_policy == "monitor":
                    continue
                if offline_policy == "reserve":
                    try:
                        reservation_seconds = int(policy.get("reservation_seconds", 0))
                    except (TypeError, ValueError):
                        continue
                    if (
                        last_sync is None
                        or reservation_seconds <= 0
                        or reservation_seconds > 31_536_000
                        or datetime.now(timezone.utc) >= last_sync + timedelta(seconds=reservation_seconds)
                    ):
                        continue
                elif offline_policy == "deny_new":
                    if not self._has_online_baseline:
                        # Without an online baseline there is no safe way to
                        # distinguish an existing session from a new one.
                        continue
                elif offline_policy != "last_policy":
                    # Unknown cached policy values fail safe to monitor-only.
                    continue
            excluded_users = self._policy_excluded_users(policy)
            eligible = [
                item for item in sessions
                if (legacy or str(item.get("base_id", "")) in base_ids)
                and str(item.get("base_id", "")) not in duplicate_bases
                and str(item.get("user_name", "")).casefold() not in excluded_users
            ]
            eligible.sort(key=lambda item: (str(item.get("started_at", "")), str(item.get("session_id", ""))))
            company_name = str(policy.get("company_name") or policy.get("company_id") or "локальной компании")
            policy_identity = self._policy_event_identity(policy)
            eligible_count = len(eligible)
            threshold_key = f"limit:threshold:{policy_identity}"
            if eligible_count >= limit:
                active_limit_threshold_event_keys.add(threshold_key)
                self._queue_event(
                    "limit_reached",
                    dedupe_key=threshold_key,
                    level="WARNING",
                    company_id=policy.get("company_id"),
                    company_name=company_name,
                    object_type="company",
                    object_id=str(policy.get("company_id") or policy_identity),
                    result="threshold_reached",
                    description=f"Достигнут лимит компании {company_name}: {eligible_count}/{limit} активных сеансов",
                    allow_pending=True,
                )
            if not self._last_online and offline_policy == "deny_new":
                to_terminate = [item for item in eligible if self._session_key(item) not in baseline_keys]
                reason = f"Новая сессия запрещена в автономном режиме: {company_name}"
            else:
                to_terminate = list(reversed(eligible[limit:]))
                reason = f"Превышен лимит компании {company_name} ({limit})"
            for session in to_terminate:
                session_id = str(session.get("session_id", ""))
                event_key = f"limit:policy:{policy_identity}:{session_id}"
                refusal_key = f"refusal:policy:{policy_identity}:{session_id}"
                active_limit_event_keys.add(event_key)
                event_result = "terminated"
                termination_error = ""
                try:
                    self._terminate_session(
                        session_id,
                        reason,
                        str(session.get("base_id", "")),
                    )
                except Exception as exc:
                    event_result = "refused"
                    termination_error = str(exc)
                    log.exception("Не удалось завершить лишний сеанс компании %s", company_name)
                is_offline_denial = not self._last_online and offline_policy == "deny_new"
                if is_offline_denial or termination_error:
                    active_refusal_event_keys.add(refusal_key)
                    if is_offline_denial:
                        refusal_result = "termination_failed" if termination_error else "denied"
                        refusal_description = (
                            f"Сессия запрещена автономной политикой deny_new компании {company_name}"
                        )
                        if termination_error:
                            refusal_description += f"; не удалось завершить сессию: {termination_error}"
                    else:
                        refusal_result = "failed"
                        refusal_description = f"Не удалось применить лимит к сеансу: {termination_error}"
                    self._queue_event(
                        "refusal",
                        dedupe_key=refusal_key,
                        level="ERROR" if termination_error else "WARNING",
                        company_id=policy.get("company_id"),
                        company_name=company_name,
                        user_name=str(session.get("user_name", "")),
                        object_type="session",
                        object_id=session_id,
                        result=refusal_result,
                        description=refusal_description,
                    )
                self._queue_event(
                    "limit_reached",
                    dedupe_key=event_key,
                    level="WARNING",
                    company_id=policy.get("company_id"),
                    company_name=company_name,
                    user_name=str(session.get("user_name", "")),
                    object_type="session",
                    object_id=session_id,
                    result=event_result,
                    description=f"{reason}; пользователь {session.get('user_name', '—')}",
                )

        self._clear_event_dedupe_prefix("limit:policy:", active_limit_event_keys)
        self._clear_event_dedupe_prefix("limit:threshold:", active_limit_threshold_event_keys)
        self._clear_event_dedupe_prefix("refusal:policy:", active_refusal_event_keys)

    @staticmethod
    def _session_key(session: dict[str, Any]) -> tuple[str, str, str, str]:
        return (
            str(session.get("base_id", "")),
            str(session.get("session_id", "")),
            str(session.get("process_id", "")),
            str(session.get("started_at", "")),
        )

    @staticmethod
    def _parse_timestamp(value: object) -> datetime | None:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def _effective_company_policies(self) -> list[dict[str, Any]]:
        companies = self.policy.get("companies")
        if isinstance(companies, list) and companies:
            return [item for item in companies if isinstance(item, dict)]
        return [self.policy]

    @staticmethod
    def _policy_base_ids(policy: dict[str, Any]) -> set[str]:
        raw_bases = policy.get("bases", [])
        if not isinstance(raw_bases, list):
            return set()
        return {
            str(item.get("base_id", "")).strip()
            for item in raw_bases
            if isinstance(item, dict) and str(item.get("base_id", "")).strip()
        }

    def _policy_for_base(self, base_id: str) -> dict[str, Any]:
        matching = [
            policy for policy in self._effective_company_policies()
            if base_id and base_id in self._policy_base_ids(policy)
        ]
        if len(matching) == 1:
            return matching[0]
        policies = self._effective_company_policies()
        if not matching and len(policies) == 1 and policies[0] is self.policy:
            return self.policy
        return {}

    @staticmethod
    def _policy_excluded_users(policy: dict[str, Any]) -> set[str]:
        values = policy.get("excluded_users", [])
        if isinstance(values, str):
            candidates = values.replace(";", "\n").splitlines()
        elif isinstance(values, (list, tuple, set)):
            candidates = values
        else:
            candidates = []
        return {str(value).casefold() for value in candidates if str(value).strip()}

    def _control_enabled(self) -> bool:
        companies = self.policy.get("companies")
        if isinstance(companies, list) and companies:
            return any(isinstance(item, dict) and item.get("control_enabled") for item in companies)
        return bool(self.policy.get("control_enabled"))

    def _total_limit(self) -> int:
        companies = self.policy.get("companies")
        if isinstance(companies, list) and companies:
            return sum(int(item.get("limit", 0)) for item in companies if isinstance(item, dict))
        return int(self.policy.get("limit", 0))

    def _policy_limit_reached(self) -> bool:
        sessions = self._last_snapshot.get("sessions", [])
        policies = self._effective_company_policies()
        base_claims: dict[str, int] = {}
        duplicate_bases: set[str] = set()
        for index, policy in enumerate(policies):
            for base_id in self._policy_base_ids(policy):
                if base_id in base_claims and base_claims[base_id] != index:
                    duplicate_bases.add(base_id)
                else:
                    base_claims[base_id] = index
        for policy in policies:
            limit = int(policy.get("limit", 0))
            mode = str(policy.get("mode", "")).strip().casefold()
            limit_active = bool(policy.get("limit_active", limit > 0))
            restrictive_modes = {
                "restrict", "restricting", "restriction", "restrictive", "enforce", "enforcing",
                "limit", "limiting", "limit_sessions", "ограничение", "ограничивать",
            }
            restrictive = (
                mode in restrictive_modes or (mode in {"monitor", "monitoring"} and limit_active)
                if mode
                else limit_active
            )
            if not policy.get("control_enabled") or not limit_active or limit < 0 or not restrictive:
                continue
            base_ids = self._policy_base_ids(policy)
            legacy = policy is self.policy
            if not legacy and not base_ids:
                continue
            excluded = self._policy_excluded_users(policy)
            counted = [
                item for item in sessions
                if (legacy or str(item.get("base_id", "")) in base_ids)
                and str(item.get("base_id", "")) not in duplicate_bases
                and str(item.get("user_name", "")).casefold() not in excluded
            ]
            if len(counted) >= limit:
                return True
        return False

    def _connection_state(self, *, local_error: str = "") -> str:
        if not self.config.server_url:
            return "DISABLED"
        if not self.config.agent_token and not self.config.registration_token:
            return "DISABLED"
        error = local_error or self._last_error
        if error:
            network_errors = (
                "timed out", "timeout", "connection refused", "connection reset",
                "network is unreachable", "name or service not known", "temporary failure in name resolution",
                "no route to host", "remote end closed connection", "getaddrinfo failed", "actively refused",
                "winerror 10051", "winerror 10060", "winerror 10061", "winerror 11001", "winerror 1231",
            )
            lowered = error.casefold()
            if not local_error and any(marker in lowered for marker in network_errors):
                return "OFFLINE"
            return "ERROR"
        if not self._network_attempted:
            return "CONNECTING"
        if not self._last_online:
            return "CONNECTING"
        return "WARNING" if self._policy_limit_reached() else "ONLINE"

    def _write_status(self, snapshot: dict[str, Any], *, local_error: str = "") -> None:
        now = datetime.now(timezone.utc).isoformat()
        state = self._connection_state(local_error=local_error)
        try:
            parsed_url = urlsplit(self.config.server_url)
            visible_netloc = parsed_url.netloc.rsplit("@", 1)[-1]
            visible_server_url = urlunsplit((parsed_url.scheme, visible_netloc, parsed_url.path, "", ""))
        except ValueError:
            visible_server_url = ""
        status = {
            "connection_state": state,
            "online": self._last_online,
            "error": local_error or self._last_error,
            "registration_state": (
                "registered" if self.config.agent_token
                else "pending" if self.config.registration_token
                else "needs_code"
            ),
            "service_running": self.service_running,
            "agent_id": self.config.agent_id,
            "agent_name": self.config.name or str(snapshot.get("hostname", "")),
            "server_url": visible_server_url,
            "agent_version": VERSION,
            "protocol_version": PROTOCOL_VERSION,
            "os_type": str(snapshot.get("os_type", "")),
            "os_version": str(snapshot.get("os_version", "")),
            "base_count": len(snapshot.get("bases", [])),
            "session_count": len(snapshot.get("sessions", [])),
            "control_enabled": self._control_enabled(),
            "limit": self._total_limit(),
            "monitor_interval_seconds": self.config.monitor_interval_seconds,
            "heartbeat_interval": self.config.heartbeat_interval,
            "auto_reconnect": self.config.auto_reconnect,
            "last_scan": self._last_local_scan,
            "last_sync": self._last_sync,
            "updated_at": now,
        }
        detailed_snapshot = {
            **snapshot,
            "policy": {
                "company_id": self.policy.get("company_id"),
                "company_name": self.policy.get("company_name", ""),
                "control_enabled": self._control_enabled(),
                "limit": self._total_limit(),
                "companies": [
                    {
                        "company_id": item.get("company_id"),
                        "company_name": item.get("company_name", ""),
                        "mode": item.get("mode", ""),
                        "control_enabled": bool(item.get("control_enabled")),
                        "limit_active": bool(item.get("limit_active")),
                        "limit": int(item.get("limit", 0)),
                        "excluded_users": item.get("excluded_users", []),
                        "offline_policy": item.get("offline_policy", "last_policy"),
                        "reservation_seconds": int(item.get("reservation_seconds", 0)),
                        "bases": item.get("bases", []),
                    }
                    for item in self._effective_company_policies()
                    if item is not self.policy
                ],
            },
        }
        save_private_json(self.snapshot_path, detailed_snapshot)
        save_json(self.status_path, status)

    def cycle(self, *, force_network: bool = False, scan: bool = True) -> None:
        self._reload_config()
        client = AgentApiClient(self.config.server_url, verify_tls=self.config.verify_tls)
        local_error = ""
        fresh_snapshot = False
        if scan:
            try:
                snapshot = self.collect()
                fresh_snapshot = True
                self._clear_event_dedupe_prefix("error:collection:")
                self._last_local_scan = datetime.now(timezone.utc).isoformat()
                self._last_snapshot = {
                    "captured_at": self._last_local_scan,
                    "system": {
                        key: snapshot.get(key, "")
                        for key in ("hostname", "ip_address", "os_type", "os_version", "architecture")
                    },
                    "bases": snapshot.get("bases", []),
                    "sessions": snapshot.get("sessions", []),
                }
            except Exception as exc:
                log.exception("Не удалось собрать локальное состояние Client Agent")
                local_error = f"Не удалось обновить локальное состояние: {exc}"
                self._queue_error_event("collection", str(exc))
                snapshot = {
                    **self._identity(),
                    "bases": self._last_snapshot.get("bases", []),
                    "sessions": self._last_snapshot.get("sessions", []),
                }
        else:
            snapshot = {
                **self._identity(),
                "bases": self._last_snapshot.get("bases", []),
                "sessions": self._last_snapshot.get("sessions", []),
                "current_limit": self._total_limit(),
            }

        now = time.monotonic()
        network_due = now - self._last_heartbeat >= self.config.heartbeat_interval
        # The marker is writable by interactive users for a sync request only.
        # Rate-limit forced heartbeats so it cannot be used to create a request storm.
        force_network = bool(force_network and now - self._last_heartbeat >= 5)
        should_attempt = force_network or (
            network_due and (self.config.auto_reconnect or self._last_online or not self._network_attempted)
        )
        if should_attempt and not local_error:
            self._last_heartbeat = now
            self._network_attempted = True
            try:
                self._register(client)
                event_batch = self._event_batch()
                response = client.heartbeat(
                    self.config.agent_id,
                    self.config.agent_token,
                    snapshot,
                    event_batch,
                )
                self._acknowledge_event_batch(event_batch)
                self._clear_event_dedupe_prefix("error:transport:")
                self._clear_event_dedupe_prefix("error:sync:")
                policy = response.get("policy") if isinstance(response.get("policy"), dict) else {}
                commands = policy.pop("commands", []) if isinstance(policy, dict) else []
                self.policy.update(policy)
                if isinstance(policy.get("companies"), list) and "company_id" not in policy:
                    self.policy["company_id"] = None
                    self.policy["company_name"] = ""
                if isinstance(policy.get("companies"), list) and not policy["companies"]:
                    legacy_fields = {"company_id", "control_enabled", "limit_active", "limit", "excluded_users"}
                    if not legacy_fields.intersection(policy):
                        self.policy.update({
                            "company_id": None,
                            "control_enabled": False,
                            "limit_active": False,
                            "limit": 0,
                            "excluded_users": [],
                        })
                save_private_json(self.policy_path, self.policy)
                self._execute_commands(client, commands)
                self._last_online, self._last_error = True, ""
                self._last_sync = datetime.now(timezone.utc).isoformat()
                self._last_online_sessions = list(snapshot.get("sessions", []))
                self._has_online_baseline = True
                save_private_json(self.online_snapshot_path, {
                    "captured_at": self._last_sync,
                    "sessions": self._last_online_sessions,
                })
            except AgentApiError as exc:
                self._last_online, self._last_error = False, str(exc)
                self._queue_error_event("transport", str(exc))
                log.warning("Центральный сервер недоступен: %s", exc)
            except Exception as exc:
                self._last_online, self._last_error = False, str(exc)
                self._queue_error_event("sync", str(exc))
                log.exception("Ошибка синхронизации Client Agent")

        if fresh_snapshot:
            self._enforce(snapshot.get("sessions", []))
        self._write_status(self._last_snapshot, local_error=local_error)

    def run(self) -> None:
        log.info("Client Agent запущен")
        next_scan = 0.0
        try:
            while not self.stop_event.is_set():
                with self._sync_lock:
                    force_network = self._sync_requested
                    self._sync_requested = False
                force_network = consume_service_sync(self.platform.paths.data_dir()) or force_network
                now = time.monotonic()
                scan_due = force_network or now >= next_scan
                retry_allowed = self.config.auto_reconnect or self._last_online or not self._network_attempted
                network_due = bool(self.config.server_url) and retry_allowed and (
                    now - self._last_heartbeat >= self.config.heartbeat_interval
                )
                if scan_due or network_due:
                    try:
                        self.cycle(force_network=force_network or network_due, scan=scan_due)
                    except Exception as exc:
                        self._last_online, self._last_error = False, str(exc)
                        log.exception("Ошибка цикла мониторинга Client Agent")
                        self._write_status(self._last_snapshot, local_error=str(exc))
                    if scan_due:
                        next_scan = time.monotonic() + self.config.monitor_interval_seconds
                now = time.monotonic()
                wait_seconds = 1.0
                if next_scan > now:
                    wait_seconds = min(wait_seconds, next_scan - now)
                retry_allowed = self.config.auto_reconnect or self._last_online or not self._network_attempted
                if self.config.server_url and retry_allowed:
                    next_network = self._last_heartbeat + self.config.heartbeat_interval
                    if next_network > now:
                        wait_seconds = min(wait_seconds, next_network - now)
                self.refresh_event.wait(max(0.05, wait_seconds))
                self.refresh_event.clear()
        finally:
            if self.service_mode:
                self.set_service_running(False)
            log.info("Client Agent остановлен")

    def stop(self) -> None:
        self.stop_event.set()
        self.refresh_event.set()
