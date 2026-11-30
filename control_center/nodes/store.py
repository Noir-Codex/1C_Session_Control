from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from control_center.snapshots import normalize_node_snapshot
from shared.protocol import SERVER_NODE_COMMAND_TYPES

# Identities are embedded in UI/API URL paths, so restrict them to URL-safe text.
_COMPONENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
# Commands that were not acknowledged in time are failed instead of being
# executed long after the administrator's decision (stale PID/session risk).
COMMAND_TTL_SECONDS = {"terminate_session": 60 * 60}
DEFAULT_COMMAND_TTL_SECONDS = 24 * 60 * 60


def command_ttl_seconds(command_type: str) -> int:
    return COMMAND_TTL_SECONDS.get(command_type, DEFAULT_COMMAND_TTL_SECONDS)


def valid_component_id(value: str) -> bool:
    return bool(_COMPONENT_ID.fullmatch(value))


class NodeStoreError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class NodeStore:
    """SQLite storage for Server Node identities, snapshots and command queues."""

    def __init__(self, database_path: Path, *, offline_seconds: int = 60) -> None:
        self.database_path = database_path
        self.offline_seconds = max(15, int(offline_seconds))
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS server_nodes (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    hostname TEXT NOT NULL,
                    ip_address TEXT NOT NULL DEFAULT '',
                    os_type TEXT NOT NULL DEFAULT '',
                    os_version TEXT NOT NULL DEFAULT '',
                    architecture TEXT NOT NULL DEFAULT '',
                    node_version TEXT NOT NULL DEFAULT '',
                    capabilities TEXT NOT NULL DEFAULT '{}',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    auth_token_hash TEXT NOT NULL,
                    snapshot TEXT NOT NULL DEFAULT '{}',
                    last_error TEXT NOT NULL DEFAULT '',
                    registered_at TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    last_heartbeat_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS node_commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    node_id TEXT NOT NULL REFERENCES server_nodes(id) ON DELETE CASCADE,
                    command_type TEXT NOT NULL,
                    payload TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    delivered_at TEXT,
                    completed_at TEXT,
                    result TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_node_commands_pending
                    ON node_commands(node_id, status, id);
                """
            )
            columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(server_nodes)")}
            if "enabled" not in columns:
                connection.execute("ALTER TABLE server_nodes ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
            if "last_heartbeat_at" not in columns:
                connection.execute("ALTER TABLE server_nodes ADD COLUMN last_heartbeat_at TEXT NOT NULL DEFAULT ''")
            command_columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(node_commands)")}
            if "expires_at" not in command_columns:
                connection.execute("ALTER TABLE node_commands ADD COLUMN expires_at TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def validate_identity(identity: dict[str, Any]) -> tuple[str, str]:
        node_id = str(identity.get("node_id", "")).strip()
        hostname = str(identity.get("hostname", "")).strip()
        if not valid_component_id(node_id):
            raise NodeStoreError("Некорректный идентификатор серверного узла")
        if not hostname:
            raise NodeStoreError("Узел не передал имя компьютера")
        return node_id, hostname

    def register(self, identity: dict[str, Any]) -> tuple[str, str]:
        """Register a node or re-register an existing identity with a new token.

        The caller has already consumed a valid one-time code, so an existing
        node_id (reinstall, lost registration response) is re-bound: its token
        is rotated and the old one stops working. The enable/disable decision
        of the administrator is preserved.
        """
        node_id, hostname = self.validate_identity(identity)
        token = secrets.token_urlsafe(32)
        now = _now()
        values = (
            str(identity.get("name") or hostname)[:120],
            hostname[:255],
            str(identity.get("ip_address", ""))[:128],
            str(identity.get("os_type", ""))[:64],
            str(identity.get("os_version", ""))[:255],
            str(identity.get("architecture", ""))[:64],
            str(identity.get("node_version", ""))[:64],
            json.dumps(identity.get("capabilities") or {}, ensure_ascii=False),
            _token_hash(token),
        )
        with closing(self._connect()) as connection, connection:
            existing = connection.execute("SELECT 1 FROM server_nodes WHERE id = ?", (node_id,)).fetchone()
            if existing:
                connection.execute(
                    """UPDATE server_nodes SET name = ?, hostname = ?, ip_address = ?, os_type = ?,
                       os_version = ?, architecture = ?, node_version = ?, capabilities = ?,
                       auth_token_hash = ?, last_seen = ? WHERE id = ?""",
                    (*values, now, node_id),
                )
            else:
                connection.execute(
                    """INSERT INTO server_nodes
                       (name, hostname, ip_address, os_type, os_version, architecture,
                        node_version, capabilities, auth_token_hash, id, registered_at, last_seen)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (*values, node_id, now, now),
                )
        return node_id, token

    def authenticate(self, node_id: str, token: str) -> bool:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT auth_token_hash FROM server_nodes WHERE id = ?", (node_id,)
            ).fetchone()
        return bool(row and token and hmac.compare_digest(str(row[0]), _token_hash(token)))

    def heartbeat(self, node_id: str, payload: dict[str, Any], remote_ip: str) -> list[dict[str, Any]]:
        snapshot = normalize_node_snapshot(payload.get("snapshot")) if isinstance(payload.get("snapshot"), dict) else {}
        now = _now()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """UPDATE server_nodes SET ip_address = ?, node_version = ?, capabilities = ?,
                   snapshot = ?, last_error = ?, last_seen = ?, last_heartbeat_at = ? WHERE id = ?""",
                (
                    str(payload.get("ip_address") or remote_ip)[:128],
                    str(payload.get("node_version", ""))[:64],
                    json.dumps(payload.get("capabilities") or {}, ensure_ascii=False),
                    json.dumps(snapshot, ensure_ascii=False),
                    str(payload.get("error", ""))[:4000],
                    now,
                    now,
                    node_id,
                ),
            )
            if cursor.rowcount == 0:
                raise NodeStoreError("Серверный узел не зарегистрирован")
            enabled_row = connection.execute("SELECT enabled FROM server_nodes WHERE id = ?", (node_id,)).fetchone()
            if enabled_row is None or not bool(enabled_row["enabled"]):
                return []
            connection.execute(
                """UPDATE node_commands SET status = 'failed', completed_at = ?, result = 'expired'
                   WHERE node_id = ? AND status IN ('pending', 'delivered')
                     AND expires_at != '' AND expires_at <= ?""",
                (now, node_id, now),
            )
            rows = connection.execute(
                """SELECT id, command_type, payload, created_at, expires_at FROM node_commands
                   WHERE node_id = ? AND status IN ('pending', 'delivered') ORDER BY id LIMIT 25""",
                (node_id,),
            ).fetchall()
            ids = [int(row["id"]) for row in rows]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                connection.execute(
                    f"UPDATE node_commands SET status = 'delivered', delivered_at = ? WHERE id IN ({placeholders})",
                    (_now(), *ids),
                )
        # "id"/"type"/"payload" is the established contract; the remaining keys
        # are additive so a node can verify the target and the command age.
        return [
            {
                "id": int(row["id"]),
                "type": str(row["command_type"]),
                "payload": json.loads(row["payload"]),
                "command_id": int(row["id"]),
                "target_id": node_id,
                "created_at": str(row["created_at"]),
                "expires_at": str(row["expires_at"] or ""),
            }
            for row in rows
        ]

    def acknowledge(self, node_id: str, command_id: int, success: bool, result: str) -> None:
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """UPDATE node_commands SET status = ?, completed_at = ?, result = ?
                   WHERE id = ? AND node_id = ? AND status = 'delivered'""",
                ("completed" if success else "failed", _now(), result[:4000], command_id, node_id),
            )
            if cursor.rowcount == 0:
                raise NodeStoreError("Команда не найдена для этого узла, ещё не доставлена или уже завершена")

    def queue_command(self, node_id: str, command_type: str, payload: dict[str, Any] | None = None) -> int:
        if command_type not in SERVER_NODE_COMMAND_TYPES:
            raise NodeStoreError("Неизвестный тип команды")
        with closing(self._connect()) as connection, connection:
            node = connection.execute("SELECT enabled FROM server_nodes WHERE id = ?", (node_id,)).fetchone()
            if node is None:
                raise NodeStoreError("Серверный узел не найден")
            if not bool(node["enabled"]):
                raise NodeStoreError("Серверный узел отключён")
            created = datetime.now(timezone.utc)
            expires = created + timedelta(seconds=command_ttl_seconds(command_type))
            cursor = connection.execute(
                """INSERT INTO node_commands (node_id, command_type, payload, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (node_id, command_type, json.dumps(payload or {}, ensure_ascii=False),
                 created.isoformat(), expires.isoformat()),
            )
            return int(cursor.lastrowid)

    def set_enabled(self, node_id: str, enabled: bool) -> None:
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                "UPDATE server_nodes SET enabled = ? WHERE id = ?",
                (int(enabled), node_id),
            )
            if cursor.rowcount == 0:
                raise NodeStoreError("Серверный узел не найден")
            if not enabled:
                connection.execute(
                    """UPDATE node_commands SET status = 'failed', completed_at = ?, result = ?
                       WHERE node_id = ? AND status IN ('pending', 'delivered')""",
                    (_now(), "Узел отключён до выполнения команды", node_id),
                )

    def deregister(self, node_id: str) -> None:
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute("DELETE FROM server_nodes WHERE id = ?", (node_id,))
            if cursor.rowcount == 0:
                raise NodeStoreError("Серверный узел не найден")

    def _view(self, connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        enabled = bool(row["enabled"])
        has_heartbeat = bool(str(row["last_heartbeat_at"] or ""))
        try:
            seen = datetime.fromisoformat(str(row["last_seen"]))
            heartbeat_online = datetime.now(timezone.utc) - seen <= timedelta(seconds=self.offline_seconds)
        except ValueError:
            heartbeat_online = False
        heartbeat_online = has_heartbeat and heartbeat_online
        online = enabled and heartbeat_online
        last_error = str(row["last_error"])
        state = (
            "DISABLED" if not enabled else
            "CONNECTING" if not has_heartbeat else
            "ERROR" if last_error and not heartbeat_online else
            "DEGRADED" if last_error else
            "ONLINE" if heartbeat_online else "OFFLINE"
        )
        status_label = {
            "DISABLED": "Отключён",
            "CONNECTING": "Подключение",
            "ERROR": "Ошибка",
            "DEGRADED": "Есть проблемы",
            "ONLINE": "Онлайн",
            "OFFLINE": "Не в сети",
        }[state]
        stored = json.loads(str(row["snapshot"]) or "{}")
        snapshot = normalize_node_snapshot(stored) if stored else {}
        servers = snapshot.get("servers") if isinstance(snapshot.get("servers"), list) else []
        clusters = sum(len(item.get("clusters", [])) for item in servers if isinstance(item, dict))
        bases = sum(
            len(cluster.get("infobases", []))
            for item in servers if isinstance(item, dict)
            for cluster in item.get("clusters", []) if isinstance(cluster, dict)
        )
        sessions = sum(
            len(cluster.get("sessions", []))
            for item in servers if isinstance(item, dict)
            for cluster in item.get("clusters", []) if isinstance(cluster, dict)
        )
        commands = [dict(item) for item in connection.execute(
            """SELECT id, command_type, status, created_at, completed_at, result
               FROM node_commands WHERE node_id = ? ORDER BY id DESC LIMIT 30""",
            (row["id"],),
        )]
        return {
            **dict(row),
            "online": online,
            "heartbeat_online": heartbeat_online,
            "state": state,
            "status": status_label,
            "capabilities": json.loads(str(row["capabilities"]) or "{}"),
            "snapshot": snapshot,
            "cluster_count": clusters,
            "base_count": bases,
            "session_count": sessions,
            "commands": commands,
        }

    def list_nodes(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as connection:
            rows = connection.execute("SELECT * FROM server_nodes ORDER BY name COLLATE NOCASE").fetchall()
            return [self._view(connection, row) for row in rows]

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM server_nodes WHERE id = ?", (node_id,)).fetchone()
            return self._view(connection, row) if row else None
