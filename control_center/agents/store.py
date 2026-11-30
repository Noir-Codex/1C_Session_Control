from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from control_center.nodes.store import command_ttl_seconds, valid_component_id
from shared.protocol import COMMAND_TYPES


class AgentStoreError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AgentStore:
    """SQLite persistence for registered agents, snapshots and command queue."""

    def __init__(self, database_path: Path, *, offline_seconds: int = 60) -> None:
        self.database_path = database_path
        self.offline_seconds = max(15, offline_seconds)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS agents (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    hostname TEXT NOT NULL,
                    company_id INTEGER,
                    ip_address TEXT NOT NULL DEFAULT '',
                    os_type TEXT NOT NULL DEFAULT '',
                    os_version TEXT NOT NULL DEFAULT '',
                    architecture TEXT NOT NULL DEFAULT '',
                    agent_version TEXT NOT NULL DEFAULT '',
                    capabilities TEXT NOT NULL DEFAULT '{}',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    auth_token_hash TEXT NOT NULL,
                    control_enabled INTEGER NOT NULL DEFAULT 0,
                    local_limit INTEGER NOT NULL DEFAULT 0,
                    excluded_users TEXT NOT NULL DEFAULT '',
                    registered_at TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    last_heartbeat_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS agent_bases (
                    agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
                    base_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    path TEXT NOT NULL,
                    available INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (agent_id, base_id)
                );
                CREATE TABLE IF NOT EXISTS agent_sessions (
                    agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
                    session_id TEXT NOT NULL,
                    base_id TEXT NOT NULL DEFAULT '',
                    base_name TEXT NOT NULL DEFAULT '',
                    user_name TEXT NOT NULL DEFAULT '',
                    application TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL DEFAULT '',
                    process_id INTEGER,
                    PRIMARY KEY (agent_id, session_id)
                );
                CREATE TABLE IF NOT EXISTS agent_commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
                    command_type TEXT NOT NULL,
                    payload TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    delivered_at TEXT,
                    completed_at TEXT,
                    result TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_agent_commands_pending
                    ON agent_commands(agent_id, status, id);
                """
            )
            columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(agents)")}
            if "enabled" not in columns:
                connection.execute("ALTER TABLE agents ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
            if "last_heartbeat_at" not in columns:
                connection.execute("ALTER TABLE agents ADD COLUMN last_heartbeat_at TEXT NOT NULL DEFAULT ''")
            command_columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(agent_commands)")}
            if "expires_at" not in command_columns:
                connection.execute("ALTER TABLE agent_commands ADD COLUMN expires_at TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def validate_identity(identity: dict[str, Any]) -> tuple[str, str]:
        agent_id = str(identity.get("agent_id", "")).strip()
        hostname = str(identity.get("hostname", "")).strip()
        if not valid_component_id(agent_id):
            raise AgentStoreError("Некорректный идентификатор агента")
        if not hostname:
            raise AgentStoreError("Агент не передал имя компьютера")
        return agent_id, hostname

    def register(self, identity: dict[str, Any]) -> tuple[str, str]:
        """Register an agent, or rotate the token of an existing identity.

        Called only after a valid registration code was accepted.
        """
        agent_id, hostname = self.validate_identity(identity)
        issued_token = secrets.token_urlsafe(32)
        now = _now()
        values = (
            str(identity.get("name") or hostname)[:120],
            hostname[:255],
            str(identity.get("ip_address", ""))[:128],
            str(identity.get("os_type", ""))[:64],
            str(identity.get("os_version", ""))[:255],
            str(identity.get("architecture", ""))[:64],
            str(identity.get("agent_version", ""))[:64],
            json.dumps(identity.get("capabilities") or {}, ensure_ascii=False),
            _token_hash(issued_token),
        )
        with closing(self._connect()) as connection, connection:
            existing = connection.execute("SELECT 1 FROM agents WHERE id = ?", (agent_id,)).fetchone()
            if existing:
                connection.execute(
                    """UPDATE agents SET name = ?, hostname = ?, ip_address = ?, os_type = ?, os_version = ?,
                       architecture = ?, agent_version = ?, capabilities = ?, auth_token_hash = ?,
                       last_seen = ? WHERE id = ?""",
                    (*values, now, agent_id),
                )
            else:
                connection.execute(
                    """INSERT INTO agents
                       (name, hostname, ip_address, os_type, os_version, architecture,
                        agent_version, capabilities, auth_token_hash, id, registered_at, last_seen)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (*values, agent_id, now, now),
                )
        return agent_id, issued_token

    def authenticate(self, agent_id: str, token: str) -> bool:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT auth_token_hash FROM agents WHERE id = ?", (agent_id,)
            ).fetchone()
        return bool(row and token and hmac.compare_digest(str(row[0]), _token_hash(token)))

    def heartbeat(self, agent_id: str, payload: dict[str, Any], remote_ip: str) -> dict[str, Any]:
        bases = payload.get("bases") if isinstance(payload.get("bases"), list) else []
        sessions = payload.get("sessions") if isinstance(payload.get("sessions"), list) else []
        now = _now()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """UPDATE agents SET ip_address = ?, agent_version = ?, capabilities = ?, last_seen = ?,
                   last_heartbeat_at = ?
                   WHERE id = ?""",
                (
                    str(payload.get("ip_address") or remote_ip)[:128],
                    str(payload.get("agent_version", ""))[:64],
                    json.dumps(payload.get("capabilities") or {}, ensure_ascii=False),
                    now,
                    now,
                    agent_id,
                ),
            )
            if cursor.rowcount == 0:
                raise AgentStoreError("Агент не зарегистрирован")
            connection.execute("DELETE FROM agent_bases WHERE agent_id = ?", (agent_id,))
            connection.executemany(
                """INSERT INTO agent_bases (agent_id, base_id, name, path, available)
                   VALUES (?, ?, ?, ?, ?)""",
                [(
                    agent_id,
                    str(item.get("base_id") or item.get("path") or "")[:512],
                    str(item.get("name") or item.get("path") or "")[:255],
                    str(item.get("path", ""))[:2048],
                    int(bool(item.get("available", True))),
                ) for item in bases if isinstance(item, dict) and (item.get("base_id") or item.get("path"))],
            )
            connection.execute("DELETE FROM agent_sessions WHERE agent_id = ?", (agent_id,))
            connection.executemany(
                """INSERT INTO agent_sessions
                   (agent_id, session_id, base_id, base_name, user_name, application, started_at, process_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                [(
                    agent_id,
                    str(item.get("session_id", ""))[:255],
                    str(item.get("base_id", ""))[:512],
                    str(item.get("base_name", ""))[:255],
                    str(item.get("user_name", ""))[:255],
                    str(item.get("application", ""))[:128],
                    str(item.get("started_at", ""))[:64],
                    int(item["process_id"]) if item.get("process_id") is not None else None,
                ) for item in sessions if isinstance(item, dict) and item.get("session_id")],
            )
            agent = connection.execute(
                "SELECT company_id, control_enabled, local_limit, excluded_users, enabled FROM agents WHERE id = ?",
                (agent_id,),
            ).fetchone()
            connection.execute(
                """UPDATE agent_commands SET status = 'failed', completed_at = ?, result = 'expired'
                   WHERE agent_id = ? AND status IN ('pending', 'delivered')
                     AND expires_at != '' AND expires_at <= ?""",
                (now, agent_id, now),
            )
            commands = connection.execute(
                """SELECT id, command_type, payload, created_at, expires_at FROM agent_commands
                   WHERE agent_id = ? AND status IN ('pending', 'delivered') ORDER BY id LIMIT 25""",
                (agent_id,),
            ).fetchall() if bool(agent["enabled"]) else []
            command_ids = [int(row["id"]) for row in commands]
            if command_ids:
                placeholders = ",".join("?" for _ in command_ids)
                connection.execute(
                    f"UPDATE agent_commands SET status = 'delivered', delivered_at = ? WHERE id IN ({placeholders})",
                    (_now(), *command_ids),
                )
        return {
            "_enabled": bool(agent["enabled"]),
            "company_id": agent["company_id"],
            "control_enabled": bool(agent["enabled"]) and bool(agent["control_enabled"]),
            "limit": int(agent["local_limit"]) if bool(agent["enabled"]) else 0,
            "excluded_users": [value for value in str(agent["excluded_users"]).splitlines() if value],
            "commands": [
                {
                    "id": int(row["id"]),
                    "type": str(row["command_type"]),
                    "payload": json.loads(row["payload"]),
                    "command_id": int(row["id"]),
                    "target_id": agent_id,
                    "created_at": str(row["created_at"]),
                    "expires_at": str(row["expires_at"] or ""),
                }
                for row in commands
            ],
        }

    def acknowledge(self, agent_id: str, command_id: int, success: bool, result: str) -> None:
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """UPDATE agent_commands SET status = ?, completed_at = ?, result = ?
                   WHERE id = ? AND agent_id = ? AND status = 'delivered'""",
                ("completed" if success else "failed", _now(), result[:4000], command_id, agent_id),
            )
            if cursor.rowcount == 0:
                raise AgentStoreError("Команда не найдена для этого агента, ещё не доставлена или уже завершена")

    def queue_command(self, agent_id: str, command_type: str, payload: dict[str, Any] | None = None) -> int:
        if command_type not in COMMAND_TYPES:
            raise AgentStoreError("Неизвестный тип команды")
        with closing(self._connect()) as connection, connection:
            agent = connection.execute("SELECT enabled FROM agents WHERE id = ?", (agent_id,)).fetchone()
            if agent is None:
                raise AgentStoreError("Агент не найден")
            if not bool(agent["enabled"]):
                raise AgentStoreError("Клиентский агент отключён")
            created = datetime.now(timezone.utc)
            expires = created + timedelta(seconds=command_ttl_seconds(command_type))
            cursor = connection.execute(
                """INSERT INTO agent_commands (agent_id, command_type, payload, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (agent_id, command_type, json.dumps(payload or {}, ensure_ascii=False),
                 created.isoformat(), expires.isoformat()),
            )
            return int(cursor.lastrowid)

    def set_enabled(self, agent_id: str, enabled: bool) -> None:
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                "UPDATE agents SET enabled = ? WHERE id = ?",
                (int(enabled), agent_id),
            )
            if cursor.rowcount == 0:
                raise AgentStoreError("Агент не найден")
            if not enabled:
                connection.execute(
                    """UPDATE agent_commands SET status = 'failed', completed_at = ?, result = ?
                       WHERE agent_id = ? AND status IN ('pending', 'delivered')""",
                    (_now(), "Агент отключён до выполнения команды", agent_id),
                )

    def deregister(self, agent_id: str) -> None:
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
            if cursor.rowcount == 0:
                raise AgentStoreError("Агент не найден")

    def update_settings(
        self, agent_id: str, company_id: int | None, enabled: bool, limit: int, excluded_users: str
    ) -> None:
        if limit < 0 or limit > 1_000_000:
            raise AgentStoreError("Некорректный лимит")
        users = "\n".join(dict.fromkeys(
            value.strip() for value in excluded_users.replace(";", "\n").replace(",", "\n").splitlines()
            if value.strip()
        ))
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """UPDATE agents SET company_id = ?, control_enabled = ?, local_limit = ?, excluded_users = ?
                   WHERE id = ?""",
                (company_id, int(enabled), limit, users, agent_id),
            )
            if cursor.rowcount == 0:
                raise AgentStoreError("Агент не найден")
            component = connection.execute("SELECT enabled FROM agents WHERE id = ?", (agent_id,)).fetchone()
            if component is None or not bool(component["enabled"]):
                raise AgentStoreError("Клиентский агент отключён")
        self.queue_command(agent_id, "apply_settings", {
            "company_id": company_id,
            "control_enabled": bool(enabled),
            "limit": limit,
            "excluded_users": users.splitlines(),
        })

    def _agent_view(self, connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        agent_id = str(row["id"])
        bases = [dict(item) for item in connection.execute(
            "SELECT base_id, name, path, available FROM agent_bases WHERE agent_id = ? ORDER BY name",
            (agent_id,),
        )]
        sessions = [dict(item) for item in connection.execute(
            """SELECT session_id, base_id, base_name, user_name, application, started_at, process_id
               FROM agent_sessions WHERE agent_id = ? ORDER BY started_at""",
            (agent_id,),
        )]
        commands = [dict(item) for item in connection.execute(
            """SELECT id, command_type, status, created_at, completed_at, result
               FROM agent_commands WHERE agent_id = ? ORDER BY id DESC LIMIT 30""",
            (agent_id,),
        )]
        enabled = bool(row["enabled"])
        has_heartbeat = bool(str(row["last_heartbeat_at"] or ""))
        try:
            last_seen = datetime.fromisoformat(str(row["last_seen"]))
            heartbeat_online = datetime.now(timezone.utc) - last_seen <= timedelta(seconds=self.offline_seconds)
        except ValueError:
            heartbeat_online = False
        heartbeat_online = has_heartbeat and heartbeat_online
        online = enabled and heartbeat_online
        state = (
            "DISABLED" if not enabled else
            "CONNECTING" if not has_heartbeat else
            "ONLINE" if heartbeat_online else
            "OFFLINE"
        )
        status_label = {
            "DISABLED": "Отключён",
            "CONNECTING": "Подключение",
            "ONLINE": "Онлайн",
            "OFFLINE": "Не в сети",
        }[state]
        return {
            **dict(row),
            "online": online,
            "heartbeat_online": heartbeat_online,
            "state": state,
            "status": status_label,
            "control_enabled": bool(row["control_enabled"]),
            "capabilities": json.loads(str(row["capabilities"]) or "{}"),
            "excluded_users": tuple(value for value in str(row["excluded_users"]).splitlines() if value),
            "bases": bases,
            "sessions": sessions,
            "commands": commands,
            "base_count": len(bases),
            "session_count": len(sessions),
        }

    def list_agents(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM agents ORDER BY name COLLATE NOCASE").fetchall()
            return [self._agent_view(connection, row) for row in rows]

    def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
            return self._agent_view(connection, row) if row else None

    def count_company_sessions(
        self,
        company_id: int,
        *,
        exclude_agent_id: str = "",
        excluded_users: tuple[str, ...] = (),
    ) -> int:
        excluded = {value.casefold() for value in excluded_users}
        threshold = (datetime.now(timezone.utc) - timedelta(seconds=self.offline_seconds)).isoformat()
        query = """SELECT s.user_name FROM agent_sessions s
                   JOIN agents a ON a.id = s.agent_id
                   WHERE a.company_id = ? AND a.last_seen >= ? AND a.enabled = 1"""
        parameters: list[Any] = [company_id, threshold]
        if exclude_agent_id:
            query += " AND a.id <> ?"
            parameters.append(exclude_agent_id)
        with closing(self._connect()) as connection:
            rows = connection.execute(query, parameters).fetchall()
        return sum(1 for row in rows if str(row["user_name"]).casefold() not in excluded)

