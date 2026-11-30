from __future__ import annotations

import hashlib
import logging
import platform
import socket
import threading
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from shared.auth import ClusterCredentials
from shared.protocol import CompanyUpdatePayload, parse_update_company_payload

from server_node import VERSION
from server_node.communication import NodeApiClient, NodeApiError, NodeRegistrationConflict
from server_node.local_config import RasServer, _find_rac
from server_node.onec.discovery import DiscoveryService
from server_node.onec.rac import RacClient
from server_node.storage import NodeConfig, NodeEventOutbox, load_json, save_json

log = logging.getLogger("server-node")
INTERACTIVE = {"1cv8", "1cv8c", "webclient", "mobileclient"}
ADMINS = {"admin", "administrator", "администратор"}
# Commands already executed locally; Control Center re-delivers a command until
# it is acknowledged, so a lost acknowledgement must not re-run it.
COMMAND_JOURNAL_LIMIT = 1000
CONTROL_FLAG = "node_control_enabled"


class LocalMonitorNotReady(RuntimeError):
    pass


class ServerNodeRuntime:
    def __init__(
        self,
        config_path: Path,
        data_dir: Path,
        *,
        snapshot_provider: Callable[[], dict[str, Any]] | None = None,
        companies_provider: Callable[[], list[dict[str, Any]]] | None = None,
        company_creator: Callable[[str, list[dict[str, Any]]], object] | None = None,
        company_updater: Callable[[CompanyUpdatePayload], object] | None = None,
        credentials_provider: Callable[[], ClusterCredentials | None] | None = None,
        event_outbox: NodeEventOutbox | None = None,
    ) -> None:
        self.config_path = config_path
        self.data_dir = data_dir
        self.config = NodeConfig.load(config_path)
        self.policy_path = data_dir / "policy.json"
        self.status_path = data_dir / "status.json"
        self.policy = load_json(self.policy_path, {"companies": []})
        if not isinstance(self.policy, dict):
            self.policy = {"companies": []}
        self.command_journal_path = data_dir / "command_results.json"
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self._last_error = ""
        self.snapshot_provider = snapshot_provider
        self.companies_provider = companies_provider
        self.company_creator = company_creator
        self.company_updater = company_updater
        self.credentials_provider = credentials_provider
        self.event_outbox = event_outbox or NodeEventOutbox(data_dir / "event_outbox.json")

    def _system(self) -> dict[str, str]:
        hostname = socket.gethostname()
        try:
            address = socket.gethostbyname(hostname)
        except OSError:
            address = ""
        return {
            "hostname": hostname,
            "ip_address": address,
            "os_type": "windows" if platform.system().casefold() == "windows" else "linux",
            "os_version": platform.platform(),
            "architecture": platform.machine(),
        }

    def identity(self) -> dict[str, Any]:
        system = self._system()
        return {
            "node_id": self.config.node_id,
            "name": self.config.name or system["hostname"],
            **system,
            "node_version": VERSION,
            "capabilities": {
                "ras_monitoring": True,
                "session_termination": True,
                "offline_policy": True,
                "company_management": self.company_creator is not None,
                "company_editing": self.company_updater is not None,
            },
        }

    def _rac(self) -> RacClient:
        return RacClient(_find_rac(self.config.rac_path), timeout_seconds=30)

    def _credentials(self) -> tuple[str, str]:
        if self.credentials_provider is not None:
            credentials = self.credentials_provider()
            if credentials is not None:
                return credentials.username, credentials.password
        return "", ""

    def _server(self) -> RasServer:
        username, password = self._credentials()
        return RasServer(
            self.config.ras_name or self.config.ras_host,
            self.config.ras_host,
            int(self.config.ras_port),
            username,
            password,
        )

    def collect(self) -> dict[str, Any]:
        if self.snapshot_provider is not None:
            state = self.snapshot_provider()
            if not state.get("last_updated"):
                raise LocalMonitorNotReady("локальный монитор ожидает вход администратора кластера 1С")
            return {"servers": state.get("servers", []), "errors": state.get("errors", [])}
        snapshot = DiscoveryService(self._rac()).collect(self._server(), include_sessions=True)
        return {"servers": [asdict(snapshot)]}

    def _register(self, client: NodeApiClient) -> None:
        if self.config.node_token:
            return
        if not self.config.registration_token:
            raise NodeApiError("Узел не зарегистрирован: отсутствует код регистрации")
        try:
            response = client.register(self.identity(), self.config.registration_token)
        except NodeRegistrationConflict as exc:
            raise NodeApiError(
                "Control Center отклонил регистрацию: код уже использован, истёк или узел с этим "
                f"идентификатором уже зарегистрирован. Создайте новый код в Control Center ({exc})"
            ) from exc
        token = str(response.get("node_token") or "") if isinstance(response, dict) else ""
        if not token:
            raise NodeApiError("Control Center не вернул токен узла при регистрации")
        assigned_id = str(response.get("node_id") or "").strip()
        if assigned_id and assigned_id != self.config.node_id:
            log.warning("Control Center назначил узлу идентификатор %s", assigned_id)
            self.config.node_id = assigned_id
        self.config.node_token = token
        self.config.registration_token = ""
        self.config.save(self.config_path)
        log.warning("Server Node успешно зарегистрирован в Control Center")

    @staticmethod
    def _normalized(value: object) -> str:
        return "".join(ch for ch in str(value).casefold() if ch.isalnum())

    def _eligible(self, policy: dict[str, Any], snapshot: dict[str, Any]) -> list[dict[str, Any]]:
        raw_bases = policy.get("bases", [])
        if not isinstance(raw_bases, list):
            return []
        assigned = {
            (str(item.get("endpoint", "")), str(item.get("cluster_id", "")), str(item.get("infobase_id", "")))
            for item in raw_bases if isinstance(item, dict)
        }
        raw_excluded = policy.get("excluded_users", [])
        if not isinstance(raw_excluded, (list, tuple, set)):
            raw_excluded = []
        excluded = ADMINS | {str(value).strip().casefold() for value in raw_excluded if str(value).strip()}
        result: list[dict[str, Any]] = []
        raw_servers = snapshot.get("servers", [])
        if not isinstance(raw_servers, list):
            return result
        for server in raw_servers:
            if not isinstance(server, dict):
                continue
            endpoint = str(server.get("endpoint", ""))
            raw_clusters = server.get("clusters", [])
            if not isinstance(raw_clusters, list):
                continue
            for cluster in raw_clusters:
                if not isinstance(cluster, dict):
                    continue
                cluster_info = cluster.get("cluster", {})
                if not isinstance(cluster_info, dict):
                    continue
                cluster_id = str(cluster_info.get("id", ""))
                raw_sessions = cluster.get("sessions", [])
                if not isinstance(raw_sessions, list):
                    continue
                for session in raw_sessions:
                    if not isinstance(session, dict):
                        continue
                    key = (endpoint, cluster_id, str(session.get("infobase_id", "")))
                    user = str(session.get("user_name", "")).strip().casefold()
                    if (
                        key in assigned
                        and str(session.get("id", "")).strip()
                        and self._normalized(session.get("app_id")) in INTERACTIVE
                        and user
                        and user not in excluded
                    ):
                        result.append({**session, "endpoint": endpoint, "cluster_id": cluster_id})
        return result

    @staticmethod
    def _session_key(session: dict[str, Any]) -> tuple[str, str, str, str]:
        return (
            str(session.get("endpoint", "")),
            str(session.get("cluster_id", "")),
            str(session.get("infobase_id", "")),
            str(session.get("id", "")),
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

    def _require_credentials(self) -> None:
        if self.credentials_provider is not None and self.credentials_provider() is None:
            raise RuntimeError(
                "Нет активного входа администратора кластера 1С на Server Node; "
                "войдите в локальную панель узла и повторите команду"
            )

    def _terminate(self, endpoint: str, cluster_id: str, session_id: str, reason: str) -> str:
        self._require_credentials()
        username, password = self._credentials()
        self._rac().terminate_session(
            endpoint, cluster_id, session_id,
            username, password, reason,
        )
        return f"Сеанс {session_id} завершён"

    def _refresh_command_snapshot(self) -> dict[str, Any]:
        """Read a fresh full snapshot directly from the configured local RAS."""
        snapshot = DiscoveryService(self._rac()).collect(self._server(), include_sessions=True)
        return {"servers": [asdict(snapshot)], "errors": []}

    def _event(self, event_type: str, *, level: str = "INFO", **values: Any) -> dict[str, Any]:
        return {
            "event_type": event_type,
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "level": level,
            **values,
        }

    def _redact_secrets(self, value: object) -> str:
        clean = str(value or "")
        secrets = [self.config.node_token, self.config.registration_token, self.config.cluster_password]
        if self.credentials_provider is not None:
            try:
                credentials = self.credentials_provider()
            except Exception:
                credentials = None
            if credentials is not None:
                # The user name is not a secret; replacing it would mangle text.
                secrets.append(credentials.password)
        for secret in sorted({item for item in secrets if item}, key=len, reverse=True):
            clean = clean.replace(secret, "[redacted]")
        return clean

    def _update_collection_events(self, errors: list[dict[str, Any]]) -> None:
        active: dict[str, dict[str, Any]] = {}
        for item in errors:
            endpoint = self._redact_secrets(item.get("endpoint") or item.get("server") or "локальный RAS")
            message = self._redact_secrets(item.get("error") or "Ошибка локального опроса RAS/RAC")
            identity = hashlib.sha256(f"{endpoint}\0{message}".encode("utf-8")).hexdigest()
            active[identity] = self._event(
                "error",
                level="ERROR",
                object_type="ras_collection",
                object_id=endpoint[:255],
                result="failed",
                description=f"Ошибка локального опроса RAS/RAC на {endpoint}: {message}"[:2000],
            )
        try:
            self.event_outbox.update_active("collection.errors", active)
        except Exception:
            log.exception("Не удалось сохранить события ошибки локального опроса")

    def _update_policy_events(
        self,
        namespace: str,
        events: dict[str, dict[str, Any]],
    ) -> None:
        try:
            self.event_outbox.update_active(namespace, events)
        except Exception:
            log.exception("Не удалось сохранить локальные события политики %s", namespace)

    def _validate_command_session(self, payload: dict[str, Any]) -> tuple[str, str, str]:
        endpoint = str(payload.get("endpoint", "")).strip()
        cluster_id = str(payload.get("cluster_id", "")).strip()
        base_id = str(payload.get("base_id", "")).strip()
        session_id = str(payload.get("session_id", "")).strip()
        if not endpoint or not cluster_id or not base_id or not session_id:
            raise RuntimeError("Команда не содержит полный адрес сеанса")
        if endpoint != self._server().endpoint:
            raise RuntimeError("Целевой RAS-сервер не принадлежит этому Server Node")
        self._require_credentials()

        snapshot = self._refresh_command_snapshot()
        if not isinstance(snapshot, dict):
            raise RuntimeError("Не удалось обновить локальный снимок RAS")
        save_json(self.data_dir / "snapshot.json", snapshot)
        servers = snapshot.get("servers")
        if not isinstance(servers, list):
            raise RuntimeError("Не удалось обновить локальный снимок RAS")
        server_matches = [
            server for server in servers
            if isinstance(server, dict) and str(server.get("endpoint", "")) == endpoint
        ]
        if len(server_matches) != 1:
            raise RuntimeError("Целевой RAS-сервер отсутствует в свежем снимке")
        clusters = server_matches[0].get("clusters")
        if not isinstance(clusters, list):
            raise RuntimeError("Не удалось обновить список кластеров RAS")
        cluster_matches = [
            cluster for cluster in clusters
            if isinstance(cluster, dict)
            and isinstance(cluster.get("cluster"), dict)
            and str(cluster["cluster"].get("id", "")) == cluster_id
        ]
        if len(cluster_matches) != 1:
            raise RuntimeError("Целевой кластер изменился или отсутствует в свежем снимке")
        sessions = cluster_matches[0].get("sessions")
        if not isinstance(sessions, list):
            raise RuntimeError("Не удалось обновить сеансы целевого кластера")
        session_matches = [
            session for session in sessions
            if isinstance(session, dict) and str(session.get("id", "")) == session_id
        ]
        if len(session_matches) != 1 or str(session_matches[0].get("infobase_id", "")) != base_id:
            raise RuntimeError("Целевой сеанс устарел или принадлежит другой информационной базе")
        return endpoint, cluster_id, session_id

    def _enforce(
        self,
        snapshot: dict[str, Any],
        *,
        online: bool,
        last_sync: object,
        baseline_snapshot: dict[str, Any] | None = None,
    ) -> None:
        """Apply cached Control Center policies to this node's assigned bases.

        Local-company enforcement remains in MonitorService.  This method only
        processes the distributed policy supplied for this Server Node.
        """
        limit_events: dict[str, dict[str, Any]] = {}
        refusal_events: dict[str, dict[str, Any]] = {}
        if self.credentials_provider is not None and self.credentials_provider() is None:
            self._update_policy_events("distributed.limit.threshold", limit_events)
            self._update_policy_events("distributed.refusal", refusal_events)
            return
        policies = self.policy.get("companies", [])
        if self.policy.get(CONTROL_FLAG) is False:
            # disable_control from Control Center: observe only until enabled.
            policies = []
        if not isinstance(policies, list):
            self._update_policy_events("distributed.limit.threshold", limit_events)
            self._update_policy_events("distributed.refusal", refusal_events)
            return
        for policy in policies:
            if not isinstance(policy, dict):
                continue
            # Explicit monitor/warn modes are observe-only even when an older
            # enforcement flag happens to remain enabled in the payload.
            if str(policy.get("mode", "enforce")).casefold() != "enforce":
                continue
            if not policy.get("control_enabled") or not policy.get("limit_active"):
                continue

            try:
                limit = max(0, int(policy.get("limit", 0)))
            except (TypeError, ValueError):
                continue
            sessions = self._eligible(policy, snapshot)
            company_id = str(policy.get("company_id") or policy.get("company_name") or "")
            company_name = str(policy.get("company_name") or company_id or "компания")
            # ``limit`` is this node's share of the company limit, not the
            # company-wide limit itself.
            try:
                company_limit = int(policy["company_limit"]) if "company_limit" in policy else None
            except (TypeError, ValueError):
                company_limit = None
            limit_text = f"квоте узла {limit}" + (
                f" (общий лимит компании {company_limit})" if company_limit is not None else ""
            )
            if len(sessions) >= limit:
                threshold_fingerprint = NodeEventOutbox.fingerprint(
                    "distributed.limit.threshold", company_id
                )
                limit_events[threshold_fingerprint] = self._event(
                    "limit_reached",
                    level="WARNING",
                    company_id=company_id[:128] or None,
                    company_name=company_name[:255] or None,
                    object_type="company",
                    object_id=company_id[:255] or None,
                    result="at_or_over_limit",
                    description=(
                        f"Компания {company_name}: активных пользовательских сеансов на узле "
                        f"{len(sessions)} при {limit_text}"
                    )[:2000],
                )

            offline_mode = str(policy.get("offline_policy", "last_policy")).casefold()
            if not online:
                if offline_mode == "monitor":
                    continue
                if offline_mode == "reserve":
                    synced_at = self._parse_timestamp(last_sync)
                    try:
                        reservation_seconds = int(policy.get("reservation_seconds", 0))
                    except (TypeError, ValueError):
                        continue
                    if synced_at is None or reservation_seconds <= 0 or reservation_seconds > 31_536_000:
                        continue
                    if datetime.now(timezone.utc) >= synced_at + timedelta(seconds=reservation_seconds):
                        continue
                elif offline_mode not in {"last_policy", "deny_new"}:
                    # Unknown cached settings must fail safe to observe-only.
                    continue

            if not online and offline_mode == "deny_new":
                if not isinstance(baseline_snapshot, dict) or not isinstance(baseline_snapshot.get("servers"), list):
                    continue
                baseline = {
                    self._session_key(session)
                    for session in self._eligible(policy, baseline_snapshot)
                }
                to_terminate = [session for session in sessions if self._session_key(session) not in baseline]
            else:
                sessions.sort(key=lambda item: (str(item.get("started_at", "")), str(item.get("id", ""))))
                to_terminate = list(reversed(sessions[limit:]))

            for session in to_terminate:
                target = self._session_key(session)
                refusal_fingerprint = NodeEventOutbox.fingerprint(
                    "distributed.refusal", f"{company_id}:{target}"
                )
                try:
                    self._terminate(
                        str(session["endpoint"]), str(session["cluster_id"]), str(session["id"]),
                        (
                            f"Новая сессия запрещена в автономном режиме: {policy.get('company_name', '')}"
                            if not online and offline_mode == "deny_new"
                            else f"Превышена квота сеансов компании {policy.get('company_name', '')}"
                        ),
                    )
                    log.warning("Завершён серверный сеанс по политике компании %s", session["id"])
                    if not online and offline_mode == "deny_new":
                        refusal_events[refusal_fingerprint] = self._event(
                            "refusal",
                            level="WARNING",
                            company_id=company_id[:128] or None,
                            company_name=company_name[:255] or None,
                            user_name=str(session.get("user_name", ""))[:255] or None,
                            object_type="session",
                            object_id=str(session.get("id", ""))[:255],
                            result="blocked",
                            description=(
                                f"Новая сессия {session.get('id', '')} отклонена политикой "
                                f"deny_new в автономном режиме"
                            )[:2000],
                        )
                except Exception as exc:
                    log.exception("Не удалось завершить серверный сеанс по политике компании")
                    refusal_events[refusal_fingerprint] = self._event(
                        "refusal",
                        level="ERROR",
                        company_id=company_id[:128] or None,
                        company_name=company_name[:255] or None,
                        user_name=str(session.get("user_name", ""))[:255] or None,
                        object_type="session",
                        object_id=str(session.get("id", ""))[:255],
                        result="failed",
                        description=self._redact_secrets(
                            f"Не удалось выполнить обязательное завершение сеанса {session.get('id', '')}: {exc}"
                        )[:2000],
                    )
        self._update_policy_events("distributed.limit.threshold", limit_events)
        self._update_policy_events("distributed.refusal", refusal_events)

    def _load_command_journal(self) -> dict[str, dict[str, Any]]:
        journal = load_json(self.command_journal_path, {})
        return journal if isinstance(journal, dict) else {}

    def _save_command_journal(self, journal: dict[str, dict[str, Any]]) -> None:
        if len(journal) > COMMAND_JOURNAL_LIMIT:
            ordered = sorted(journal.items(), key=lambda item: str(item[1].get("at", "")))
            journal = dict(ordered[-COMMAND_JOURNAL_LIMIT:])
        save_json(self.command_journal_path, journal)

    def _execute_command(self, kind: str, payload: dict[str, Any]) -> str:
        if kind == "terminate_session":
            reason = " ".join(str(payload.get("reason") or "").split())[:512]
            if not reason:
                reason = "Сеанс завершён администратором"
            endpoint, cluster_id, session_id = self._validate_command_session(payload)
            return self._terminate(endpoint, cluster_id, session_id, reason)
        if kind in {"refresh_state", "restart_monitoring"}:
            self.wake_event.set()
            return "Выполнено"
        if kind == "apply_settings":
            unsupported = sorted(set(payload) - {"companies"})
            if unsupported:
                raise RuntimeError(
                    "apply_settings: неподдерживаемые параметры для Server Node: " + ", ".join(unsupported)[:300]
                )
            companies = payload.get("companies")
            if not isinstance(companies, list) or not all(isinstance(item, dict) for item in companies):
                raise RuntimeError("apply_settings: companies должен быть списком политик компаний")
            self.policy["companies"] = companies
            save_json(self.policy_path, self.policy)
            self.wake_event.set()
            return "Политики компаний применены"
        if kind in {"enable_control", "disable_control"}:
            self.policy[CONTROL_FLAG] = kind == "enable_control"
            save_json(self.policy_path, self.policy)
            self.wake_event.set()
            return (
                "Контроль по политике Control Center включён"
                if kind == "enable_control"
                else "Контроль по политике Control Center отключён; узел только наблюдает"
            )
        if kind == "create_company":
            if self.company_creator is None:
                raise RuntimeError("Создание компании доступно только в локальном приложении Server Node")
            raw_bases = payload.get("bases")
            if not isinstance(raw_bases, list) or not raw_bases:
                raise RuntimeError("Для компании нужно выбрать хотя бы одну базу")
            bases = [base for base in raw_bases if isinstance(base, dict)]
            if len(bases) != len(raw_bases):
                raise RuntimeError("Некорректный список баз компании")
            company_id = self.company_creator(str(payload.get("name", "")), bases)
            self.wake_event.set()
            return f"Компания создана локально (ID {company_id})"
        if kind == "update_company":
            if self.company_updater is None:
                raise RuntimeError("Редактирование локальных компаний недоступно в этой конфигурации Server Node")
            update = parse_update_company_payload(payload)
            result = str(self.company_updater(update) or "Изменения компании применены")
            self.wake_event.set()
            return result
        raise RuntimeError("Команда не поддерживается Server Node")

    def _commands(self, client: NodeApiClient, commands: list[dict[str, Any]]) -> None:
        if not isinstance(commands, list):
            log.error("Control Center вернул некорректный список команд")
            return
        journal = self._load_command_journal()
        # Command IDs are unique per Control Center registration; a new token
        # (re-registration, reinstalled center) starts a new ID namespace.
        namespace = hashlib.sha256(self.config.node_token.encode("utf-8")).hexdigest()[:16]
        for command in commands:
            raw_id = command.get("id") if isinstance(command, dict) else None
            try:
                command_id = 0 if isinstance(raw_id, bool) else int(raw_id)
            except (TypeError, ValueError):
                command_id = 0
            if command_id <= 0:
                log.error("Пропущена команда Control Center без корректного идентификатора")
                continue
            key = f"{namespace}:{command_id}"
            previous = journal.get(key)
            if isinstance(previous, dict):
                # Already executed: only repeat the acknowledgement.
                success = bool(previous.get("success"))
                result = str(previous.get("result", ""))
                log.info("Команда %s уже выполнена ранее; повторяется только подтверждение", command_id)
            else:
                success, result = True, "Выполнено"
                try:
                    kind = str(command.get("type", ""))
                    payload = command.get("payload") if isinstance(command.get("payload"), dict) else {}
                    claimed_target = str(payload.get("target_id") or command.get("target_id") or "").strip()
                    if claimed_target and claimed_target != self.config.node_id:
                        raise RuntimeError("Команда адресована другому Server Node")
                    result = self._execute_command(kind, payload)
                except Exception as exc:
                    success, result = False, str(exc)
                    log.error("Ошибка выполнения команды Server Node %s: %s", command_id, self._redact_secrets(exc))
                result = self._redact_secrets(result)[:4000]
                journal[key] = {
                    "success": success,
                    "result": result,
                    "at": datetime.now(timezone.utc).isoformat(),
                }
                try:
                    self._save_command_journal(journal)
                except Exception:
                    log.exception("Не удалось сохранить журнал выполненных команд")
            try:
                client.acknowledge(self.config.node_id, self.config.node_token, command_id, success, result)
            except NodeApiError as exc:
                log.warning("Не удалось подтвердить команду %s: %s", command_id, self._redact_secrets(exc))

    def cycle(self) -> None:
        snapshot: dict[str, Any]
        snapshot_fresh = False
        collection_errors: list[dict[str, Any]] = []
        try:
            snapshot = self.collect()
            snapshot_fresh = True
            self._last_error = ""
            raw_errors = snapshot.get("errors", [])
            if isinstance(raw_errors, list):
                collection_errors = [item for item in raw_errors if isinstance(item, dict)]
        except LocalMonitorNotReady as exc:
            snapshot = load_json(self.data_dir / "snapshot.json", {"servers": []})
            self._last_error = str(exc)
            log.debug("Локальный монитор ещё не получил учётные данные администратора кластера")
        except Exception as exc:
            snapshot = load_json(self.data_dir / "snapshot.json", {"servers": []})
            if not isinstance(snapshot, dict):
                snapshot = {"servers": []}
            self._last_error = self._redact_secrets(exc)
            collection_errors = [{"endpoint": "", "error": self._last_error}]
            log.error("Ошибка локального опроса RAS: %s", self._last_error)
        else:
            save_json(self.data_dir / "snapshot.json", snapshot)
        self._update_collection_events(collection_errors)
        client = NodeApiClient(self.config.center_url, verify_tls=self.config.verify_tls)
        online = False
        last_attempt = datetime.now(timezone.utc).isoformat()
        previous_status = load_json(self.status_path, {})
        if not isinstance(previous_status, dict):
            previous_status = {}
        baseline_snapshot = load_json(self.data_dir / "last_connected_snapshot.json", None)
        heartbeat_snapshot = {
            **snapshot,
            "reported_companies": [
                dict(company)
                for company in (self.companies_provider() if self.companies_provider else [])
                if isinstance(company, dict)
            ],
        }
        try:
            self._register(client)
            heartbeat_payload = {
                **self.identity(), "snapshot": heartbeat_snapshot, "error": self._last_error,
            }
            try:
                events = self.event_outbox.pending(100)
            except Exception:
                events = []
                log.exception("Не удалось прочитать очередь событий Server Node")
            response = client.heartbeat(
                self.config.node_id,
                self.config.node_token,
                heartbeat_payload,
                events=events,
            )
            if events:
                try:
                    self.event_outbox.acknowledge([str(item["event_id"]) for item in events])
                except Exception:
                    # Keep retryable events on disk when ack persistence fails.
                    log.exception("Control Center принял события, но очередь не удалось обновить")
            policy = dict(response.get("policy")) if isinstance(response.get("policy"), dict) else {}
            commands = policy.pop("commands", [])
            # The node-local control switch is owned by enable/disable_control.
            policy.pop(CONTROL_FLAG, None)
            self.policy.update(policy)
            save_json(self.policy_path, self.policy)
            self._commands(client, commands)
            online = True
            if snapshot_fresh:
                save_json(self.data_dir / "last_connected_snapshot.json", snapshot)
        except NodeApiError as exc:
            self._last_error = self._redact_secrets(exc)
            log.warning("Control Center недоступен: %s", self._last_error)
        if snapshot_fresh:
            self._enforce(
                snapshot,
                online=online,
                last_sync=last_attempt if online else previous_status.get("last_sync"),
                baseline_snapshot=baseline_snapshot,
            )
        save_json(self.status_path, {
            "online": online, "error": self._last_error, "node_id": self.config.node_id,
            "center_url": self.config.center_url,
            "server_count": len(snapshot.get("servers", [])),
            "last_attempt": last_attempt,
            "last_sync": last_attempt if online else previous_status.get("last_sync"),
        })

    def run(self) -> None:
        log.info("Server Node запущен")
        while not self.stop_event.is_set():
            self.wake_event.clear()
            try:
                self.cycle()
            except Exception:
                log.exception("Ошибка цикла Server Node")
            self.wake_event.wait(max(5, int(self.config.heartbeat_interval)))

    def stop(self) -> None:
        self.stop_event.set()
        self.wake_event.set()
