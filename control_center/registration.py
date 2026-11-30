from __future__ import annotations

import hashlib
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


class RegistrationCodeStore:
    """One-time, expiring registration codes issued by Control Center."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS registration_codes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    component_type TEXT NOT NULL,
                    code_hash TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used_at TEXT,
                    canceled_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_registration_codes_active
                    ON registration_codes(component_type, expires_at, used_at, canceled_at);
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=15)
        connection.row_factory = sqlite3.Row
        return connection

    def create(self, component_type: str, lifetime_minutes: int = 30) -> tuple[int, str, str]:
        if component_type not in {"server_node", "client_agent"}:
            raise ValueError("Неизвестный тип компонента")
        lifetime = max(5, min(int(lifetime_minutes), 24 * 60))
        code = secrets.token_urlsafe(18)
        created = _now()
        expires = created + timedelta(minutes=lifetime)
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """INSERT INTO registration_codes
                   (component_type, code_hash, created_at, expires_at)
                   VALUES (?, ?, ?, ?)""",
                (component_type, _hash(code), created.isoformat(), expires.isoformat()),
            )
            return int(cursor.lastrowid), code, expires.isoformat()

    def consume(self, component_type: str, code: str) -> bool:
        now = _now()
        with closing(self._connect()) as connection, connection:
            # Serialize concurrent registrations before reading the candidate row.
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT id, expires_at FROM registration_codes
                   WHERE component_type = ? AND code_hash = ?
                     AND used_at IS NULL AND canceled_at IS NULL""",
                (component_type, _hash(code)),
            ).fetchone()
            if row is None:
                return False
            try:
                if datetime.fromisoformat(str(row["expires_at"])) <= now:
                    return False
            except ValueError:
                return False
            connection.execute(
                """UPDATE registration_codes SET used_at = ?
                   WHERE id = ? AND used_at IS NULL AND canceled_at IS NULL AND expires_at > ?""",
                (now.isoformat(), int(row["id"]), now.isoformat()),
            )
            return connection.total_changes == 1

    def release(self, component_type: str, code: str) -> bool:
        """Return a just-consumed, still valid code after a rejected registration."""
        if not code:
            return False
        now = _now()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """UPDATE registration_codes SET used_at = NULL
                   WHERE component_type = ? AND code_hash = ? AND used_at IS NOT NULL
                     AND canceled_at IS NULL AND expires_at > ?""",
                (component_type, _hash(code), now.isoformat()),
            )
            return cursor.rowcount == 1

    def cancel(self, code_id: int) -> bool:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """UPDATE registration_codes SET canceled_at = ?
                   WHERE id = ? AND used_at IS NULL AND canceled_at IS NULL""",
                (_now().isoformat(), int(code_id)),
            )
            return connection.total_changes == 1

    def list_recent(self, component_type: str, limit: int = 20) -> list[dict[str, object]]:
        now = _now()
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT id, component_type, created_at, expires_at, used_at, canceled_at
                   FROM registration_codes WHERE component_type = ?
                   ORDER BY id DESC LIMIT ?""",
                (component_type, int(limit)),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                expired = datetime.fromisoformat(str(row["expires_at"])) <= now
            except ValueError:
                expired = True
            item["status"] = (
                "Использован" if row["used_at"] else
                "Отменён" if row["canceled_at"] else
                "Истёк" if expired else "Ожидает"
            )
            item["active"] = not expired and not row["used_at"] and not row["canceled_at"]
            result.append(item)
        return result
