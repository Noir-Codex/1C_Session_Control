from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from pydantic import ValidationError

from shared.protocol import ComponentEvent, HeartbeatEventExtension


class EventStoreError(ValueError):
    pass


_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def parse_component_events(raw: object) -> list[ComponentEvent]:
    """Validate the optional additive heartbeat event array before persistence."""
    try:
        extension = HeartbeatEventExtension.model_validate({"events": raw})
    except ValidationError as exc:
        raise EventStoreError("Некорректный список событий heartbeat") from exc
    return list(extension.events)


def _utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _date_bound(value: str, *, end: bool) -> str:
    clean = value.strip()
    if not clean:
        return ""
    try:
        if len(clean) == 10:
            selected = date.fromisoformat(clean)
            bound = datetime.combine(selected + (timedelta(days=1) if end else timedelta()), time.min)
            return _utc_iso(bound)
        parsed = datetime.fromisoformat(clean.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EventStoreError("Укажите дату в формате ГГГГ-ММ-ДД") from exc
    if end:
        parsed += timedelta(microseconds=1)
    return _utc_iso(parsed)


class EventStore:
    """Structured Control Center audit journal with bounded filtered reads."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=15)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS control_center_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    occurred_at TEXT NOT NULL,
                    company_id TEXT NOT NULL DEFAULT '',
                    company_name TEXT NOT NULL DEFAULT '',
                    source_type TEXT NOT NULL DEFAULT '',
                    source_id TEXT NOT NULL DEFAULT '',
                    source_name TEXT NOT NULL DEFAULT '',
                    event_id TEXT NOT NULL DEFAULT '',
                    base_id TEXT NOT NULL DEFAULT '',
                    cluster_id TEXT NOT NULL DEFAULT '',
                    endpoint TEXT NOT NULL DEFAULT '',
                    event_type TEXT NOT NULL,
                    level TEXT NOT NULL DEFAULT 'INFO',
                    user_name TEXT NOT NULL DEFAULT '',
                    object_type TEXT NOT NULL DEFAULT '',
                    object_id TEXT NOT NULL DEFAULT '',
                    result TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_cc_events_time
                    ON control_center_events(occurred_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS idx_cc_events_company
                    ON control_center_events(company_id, occurred_at DESC);
                CREATE INDEX IF NOT EXISTS idx_cc_events_source
                    ON control_center_events(source_type, source_id, occurred_at DESC);
                CREATE INDEX IF NOT EXISTS idx_cc_events_type_level
                    ON control_center_events(event_type, level, occurred_at DESC);
                CREATE TABLE IF NOT EXISTS control_center_component_states (
                    source_type TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    source_name TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(source_type, source_id)
                );
                CREATE TABLE IF NOT EXISTS control_center_company_limit_states (
                    company_id TEXT PRIMARY KEY,
                    company_name TEXT NOT NULL DEFAULT '',
                    session_limit INTEGER NOT NULL,
                    session_count INTEGER NOT NULL,
                    above_limit INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS control_center_component_sessions (
                    source_type TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    session_key TEXT NOT NULL,
                    base_id TEXT NOT NULL,
                    base_name TEXT NOT NULL DEFAULT '',
                    cluster_id TEXT NOT NULL DEFAULT '',
                    endpoint TEXT NOT NULL DEFAULT '',
                    session_id TEXT NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    host TEXT NOT NULL DEFAULT '',
                    app_id TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL DEFAULT '',
                    company_id TEXT NOT NULL DEFAULT '',
                    company_name TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(source_type, source_id, session_key)
                );
                CREATE INDEX IF NOT EXISTS idx_cc_sessions_source
                    ON control_center_component_sessions(source_type, source_id);
                """
            )
            columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(control_center_events)")
            }
            for column in ("event_id", "base_id", "cluster_id", "endpoint"):
                if column not in columns:
                    connection.execute(
                        f"ALTER TABLE control_center_events ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
                    )
            connection.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS idx_cc_events_component_dedupe
                   ON control_center_events(source_type, source_id, event_id)
                   WHERE event_id != ''"""
            )

    def record(
        self,
        event_type: str,
        *,
        level: str = "INFO",
        occurred_at: datetime | None = None,
        company_id: str | int | None = None,
        company_name: str = "",
        source_type: str = "",
        source_id: str = "",
        source_name: str = "",
        event_id: str = "",
        base_id: str = "",
        cluster_id: str = "",
        endpoint: str = "",
        user_name: str = "",
        object_type: str = "",
        object_id: str = "",
        result: str = "",
        description: str = "",
    ) -> int:
        clean_type = event_type.strip()
        clean_level = level.strip().upper()
        if not clean_type or len(clean_type) > 80:
            raise EventStoreError("Тип события должен содержать от 1 до 80 символов")
        if clean_level not in _LEVELS:
            raise EventStoreError("Неизвестный уровень события")
        values = (
            _utc_iso(occurred_at or datetime.now(timezone.utc)),
            str(company_id) if company_id is not None else "",
            company_name[:255],
            source_type[:32],
            source_id[:128],
            source_name[:255],
            event_id[:128],
            base_id[:512],
            cluster_id[:255],
            endpoint[:512],
            clean_type,
            clean_level,
            user_name[:255],
            object_type[:80],
            object_id[:255],
            result[:255],
            description[:4000],
        )
        with closing(self._connect()) as connection, connection:
            return self._insert_event(connection, values)

    def prune(self, *, retention_days: int = 180, max_rows: int = 500_000) -> int:
        """Bound the journal: drop rows older than the retention or beyond max_rows."""
        threshold = _utc_iso(datetime.now(timezone.utc) - timedelta(days=max(1, int(retention_days))))
        with closing(self._connect()) as connection, connection:
            removed = connection.execute(
                "DELETE FROM control_center_events WHERE occurred_at < ?", (threshold,)
            ).rowcount
            row = connection.execute(
                "SELECT id FROM control_center_events ORDER BY id DESC LIMIT 1 OFFSET ?",
                (max(1, int(max_rows)) - 1,),
            ).fetchone()
            if row is not None:
                removed += connection.execute(
                    "DELETE FROM control_center_events WHERE id < ?", (int(row[0]),)
                ).rowcount
        return int(removed)

    @staticmethod
    def _insert_event(connection: sqlite3.Connection, values: tuple[Any, ...]) -> int:
        query = """INSERT INTO control_center_events
                   (occurred_at, company_id, company_name, source_type, source_id, source_name,
                    event_id, base_id, cluster_id, endpoint, event_type, level, user_name,
                    object_type, object_id, result, description)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
        if values[6]:
            cursor = connection.execute(query.replace("INSERT INTO", "INSERT OR IGNORE INTO", 1), values)
            if cursor.rowcount:
                return int(cursor.lastrowid)
            row = connection.execute(
                """SELECT id FROM control_center_events
                   WHERE source_type = ? AND source_id = ? AND event_id = ?""",
                (values[3], values[4], values[6]),
            ).fetchone()
            return int(row[0]) if row else 0
        cursor = connection.execute(query, values)
        return int(cursor.lastrowid)

    def record_component_events(
        self,
        events: Sequence[ComponentEvent],
        *,
        source_type: str,
        source_id: str,
        source_name: str = "",
    ) -> int:
        if not events:
            return 0
        inserted = 0
        with closing(self._connect()) as connection, connection:
            for event in events:
                before = connection.total_changes
                values = self._event_values(
                    event.event_type.value,
                    level=event.level.value,
                    occurred_at=event.occurred_at,
                    company_id=event.company_id,
                    company_name=event.company_name or "",
                    source_type=source_type,
                    source_id=source_id,
                    source_name=source_name,
                    event_id=event.event_id,
                    user_name=event.user_name or "",
                    object_type=event.object_type or "",
                    object_id=event.object_id or "",
                    result=event.result or "",
                    description=event.description or "",
                )
                self._insert_event(connection, values)
                inserted += connection.total_changes - before
        return inserted

    @staticmethod
    def _event_values(
        event_type: str,
        *,
        level: str = "INFO",
        occurred_at: datetime | None = None,
        company_id: str | int | None = None,
        company_name: str = "",
        source_type: str = "",
        source_id: str = "",
        source_name: str = "",
        event_id: str = "",
        base_id: str = "",
        cluster_id: str = "",
        endpoint: str = "",
        user_name: str = "",
        object_type: str = "",
        object_id: str = "",
        result: str = "",
        description: str = "",
    ) -> tuple[Any, ...]:
        clean_type = event_type.strip()
        clean_level = level.strip().upper()
        if not clean_type or len(clean_type) > 80:
            raise EventStoreError("Тип события должен содержать от 1 до 80 символов")
        if clean_level not in _LEVELS:
            raise EventStoreError("Неизвестный уровень события")
        return (
            _utc_iso(occurred_at or datetime.now(timezone.utc)),
            str(company_id) if company_id is not None else "",
            company_name[:255],
            source_type[:32],
            source_id[:128],
            source_name[:255],
            event_id[:128],
            base_id[:512],
            cluster_id[:255],
            endpoint[:512],
            clean_type,
            clean_level,
            user_name[:255],
            object_type[:80],
            object_id[:255],
            result[:255],
            description[:4000],
        )

    def record_session_deltas(
        self,
        sessions: Sequence[Mapping[str, Any]],
        *,
        source_type: str,
        source_id: str,
        source_name: str = "",
        occurred_at: datetime | None = None,
    ) -> dict[str, int]:
        """Persist one last-good session snapshot and journal its additions/removals.

        Callers must only pass a complete, successful heartbeat snapshot. The
        baseline and generated events share a transaction so retries cannot
        duplicate a transition or lose the snapshot update.
        """
        observed = occurred_at or datetime.now(timezone.utc)
        current: dict[str, dict[str, str]] = {}
        for item in sessions:
            base_id = str(item.get("base_id") or "").strip()
            session_id = str(item.get("session_id") or "").strip()
            if not base_id or not session_id:
                continue
            cluster_id = str(item.get("cluster_id") or "")
            endpoint = str(item.get("endpoint") or "")
            identity = json.dumps(
                [base_id, cluster_id, endpoint, session_id], ensure_ascii=False, separators=(",", ":")
            )
            key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            current[key] = {
                "base_id": base_id,
                "base_name": str(item.get("base_name") or ""),
                "cluster_id": cluster_id,
                "endpoint": endpoint,
                "session_id": session_id,
                "user_name": str(item.get("user_name") or ""),
                "host": str(item.get("host") or ""),
                "app_id": str(item.get("app_id") or item.get("application") or ""),
                "started_at": str(item.get("started_at") or ""),
                "company_id": str(item.get("company_id") or ""),
                "company_name": str(item.get("company_name") or ""),
            }

        started = ended = 0
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            previous_rows = connection.execute(
                """SELECT * FROM control_center_component_sessions
                   WHERE source_type = ? AND source_id = ?""",
                (source_type, source_id),
            ).fetchall()
            previous = {str(row["session_key"]): dict(row) for row in previous_rows}

            for key in current.keys() - previous.keys():
                item = current[key]
                event_id = uuid.uuid4().hex
                values = self._event_values(
                    "session_started",
                    occurred_at=observed,
                    company_id=item["company_id"],
                    company_name=item["company_name"],
                    source_type=source_type,
                    source_id=source_id,
                    source_name=source_name,
                    event_id=event_id,
                    base_id=item["base_id"],
                    cluster_id=item["cluster_id"],
                    endpoint=item["endpoint"],
                    user_name=item["user_name"],
                    object_type="session",
                    object_id=item["session_id"],
                    result="started",
                    description=(f"Сеанс начат в базе «{item['base_name']}»" if item["base_name"] else "Сеанс начат"),
                )
                self._insert_event(connection, values)
                started += 1

            for key in previous.keys() - current.keys():
                item = previous[key]
                event_id = uuid.uuid4().hex
                values = self._event_values(
                    "session_ended",
                    occurred_at=observed,
                    company_id=item["company_id"],
                    company_name=item["company_name"],
                    source_type=source_type,
                    source_id=source_id,
                    source_name=source_name,
                    event_id=event_id,
                    base_id=item["base_id"],
                    cluster_id=item["cluster_id"],
                    endpoint=item["endpoint"],
                    user_name=item["user_name"],
                    object_type="session",
                    object_id=item["session_id"],
                    result="ended",
                    description=(f"Сеанс завершён в базе «{item['base_name']}»" if item["base_name"] else "Сеанс завершён"),
                )
                self._insert_event(connection, values)
                ended += 1

            connection.execute(
                "DELETE FROM control_center_component_sessions WHERE source_type = ? AND source_id = ?",
                (source_type, source_id),
            )
            connection.executemany(
                """INSERT INTO control_center_component_sessions
                   (source_type, source_id, session_key, base_id, base_name, cluster_id, endpoint,
                    session_id, user_name, host, app_id, started_at, company_id, company_name)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(
                    source_type, source_id, key, item["base_id"], item["base_name"], item["cluster_id"],
                    item["endpoint"], item["session_id"], item["user_name"], item["host"], item["app_id"],
                    item["started_at"], item["company_id"], item["company_name"],
                ) for key, item in current.items()],
            )
        return {"started": started, "ended": ended}

    def sync_component_states(
        self,
        nodes: Sequence[Mapping[str, Any]],
        agents: Sequence[Mapping[str, Any]],
        *,
        occurred_at: datetime | None = None,
    ) -> int:
        """Persist current component state and journal offline/reconnect edges."""
        observed = occurred_at or datetime.now(timezone.utc)
        observed_iso = _utc_iso(observed)
        components: list[tuple[str, str, str, str]] = []
        for source_type, views in (("server_node", nodes), ("client_agent", agents)):
            for view in views:
                source_id = str(view.get("id") or "").strip()
                if not source_id:
                    continue
                state = str(view.get("state") or ("ONLINE" if view.get("online") else "OFFLINE")).upper()
                source_name = str(view.get("name") or view.get("hostname") or source_id)
                components.append((source_type, source_id, source_name, state))

        state_changes = 0
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            for source_type, source_id, source_name, state in components:
                row = connection.execute(
                    """SELECT state FROM control_center_component_states
                       WHERE source_type = ? AND source_id = ?""",
                    (source_type, source_id),
                ).fetchone()
                previous = str(row["state"]).upper() if row else ""
                if row and previous != state:
                    state_changes += 1
                prior_offline = previous in {"OFFLINE", "ERROR"}
                current_offline = state in {"OFFLINE", "ERROR"}
                event_type = ""
                if row and not prior_offline and current_offline:
                    event_type = "offline"
                elif row and prior_offline and state in {"ONLINE", "DEGRADED"}:
                    event_type = "reconnect"

                if event_type:
                    event_id = uuid.uuid4().hex
                    values = self._event_values(
                        event_type,
                        level="WARNING" if event_type == "offline" else "INFO",
                        occurred_at=observed,
                        source_type=source_type,
                        source_id=source_id,
                        source_name=source_name,
                        event_id=event_id,
                        object_type="Server Node" if source_type == "server_node" else "Client Agent",
                        object_id=source_id,
                        result=state.lower(),
                        description=(
                            f"{source_name} перешёл в состояние «{state}»"
                            if event_type == "offline"
                            else f"{source_name} восстановил связь"
                        ),
                    )
                    self._insert_event(connection, values)

                connection.execute(
                    """INSERT INTO control_center_component_states
                       (source_type, source_id, source_name, state, updated_at)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(source_type, source_id) DO UPDATE SET
                         source_name = excluded.source_name,
                         state = excluded.state,
                         updated_at = excluded.updated_at""",
                    (source_type, source_id, source_name, state, observed_iso),
                )
        return state_changes

    def sync_company_limit_states(
        self,
        company_counts: Sequence[Mapping[str, Any]],
        *,
        occurred_at: datetime | None = None,
    ) -> int:
        """Record one limit_reached event for each below-to-at/above crossing.

        Each item contains company_id/name, mode, enforcement_enabled,
        session_limit and the current aggregate session_count. Non-enforced or
        unlimited companies have no active crossing state.
        """
        observed = occurred_at or datetime.now(timezone.utc)
        observed_iso = _utc_iso(observed)
        transitions = 0
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            for item in company_counts:
                company_id = str(item.get("company_id", item.get("id", ""))).strip()
                if not company_id:
                    continue
                company_name = str(item.get("company_name", item.get("name", "")))
                limit = max(0, int(item.get("session_limit", 0)))
                mode = str(item.get("mode", "monitor")).casefold()
                # Only "enforce" is applied by Server Node; see monitor.company_enforcing.
                enforced = mode == "enforce"
                if not enforced or limit <= 0:
                    connection.execute(
                        "DELETE FROM control_center_company_limit_states WHERE company_id = ?",
                        (company_id,),
                    )
                    continue

                count = max(0, int(item.get("session_count", 0)))
                above_limit = count >= limit
                prior = connection.execute(
                    "SELECT above_limit FROM control_center_company_limit_states WHERE company_id = ?",
                    (company_id,),
                ).fetchone()
                crossed = above_limit and (prior is None or not bool(prior["above_limit"]))
                if crossed:
                    event_id = uuid.uuid4().hex
                    values = self._event_values(
                        "limit_reached",
                        level="WARNING",
                        occurred_at=observed,
                        company_id=company_id,
                        company_name=company_name,
                        source_type="company",
                        source_id=company_id,
                        source_name=company_name or company_id,
                        event_id=event_id,
                        object_type="company",
                        object_id=company_id,
                        result=f"{count}/{limit}",
                        description=f"Компания «{company_name or company_id}» достигла лимита сеансов ({count} из {limit})",
                    )
                    self._insert_event(connection, values)
                    transitions += 1

                connection.execute(
                    """INSERT INTO control_center_company_limit_states
                       (company_id, company_name, session_limit, session_count, above_limit, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(company_id) DO UPDATE SET
                         company_name = excluded.company_name,
                         session_limit = excluded.session_limit,
                         session_count = excluded.session_count,
                         above_limit = excluded.above_limit,
                         updated_at = excluded.updated_at""",
                    (company_id, company_name, limit, count, int(above_limit), observed_iso),
                )
        return transitions

    def record_event(self, event_type: str, **values: Any) -> int:
        """Compatibility alias for callers using the original journal method."""
        return self.record(event_type, **values)

    def list_events(
        self,
        filters: Mapping[str, Any] | None = None,
        *,
        limit: int = 500,
        **filter_overrides: Any,
    ) -> list[dict[str, Any]]:
        """List journal rows from a mapping of filters (or legacy keywords)."""
        selected = dict(filters or {})
        limit = int(selected.pop("limit", limit))
        selected.update(filter_overrides)
        date_from = str(selected.get("date_from", ""))
        date_to = str(selected.get("date_to", ""))
        company_id = str(selected.get("company_id", ""))
        source_type = str(selected.get("source_type", ""))
        source_id = str(selected.get("source_id", ""))
        source = str(selected.get("source", "")).strip()
        event_type = str(selected.get("event_type", selected.get("type", "")))
        level = str(selected.get("level", ""))
        user_name = str(selected.get("user_name", selected.get("user", "")))
        clauses: list[str] = []
        parameters: list[Any] = []
        start = _date_bound(date_from, end=False)
        end = _date_bound(date_to, end=True)
        if start:
            clauses.append("occurred_at >= ?")
            parameters.append(start)
        if end:
            clauses.append("occurred_at < ?")
            parameters.append(end)
        for column, value in (
            ("company_id", company_id),
            ("source_type", source_type),
            ("source_id", source_id),
            ("event_type", event_type),
            ("level", level.upper()),
        ):
            clean = value.strip()
            if clean:
                clauses.append(f"{column} = ?")
                parameters.append(clean)
        if source:
            clauses.append("(source_type = ? OR source_id = ? OR source_name = ?)")
            parameters.extend((source, source, source))
        clean_user = user_name.strip()
        if clean_user:
            clauses.append("user_name LIKE ? ESCAPE '\\'")
            escaped = clean_user.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            parameters.append(f"%{escaped}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        bounded_limit = max(1, min(int(limit), 1000))
        with closing(self._connect()) as connection:
            rows = connection.execute(
                f"""SELECT id, occurred_at, company_id, company_name, source_type, source_id,
                           source_name, event_id, base_id, cluster_id, endpoint, event_type, level,
                           user_name, object_type, object_id, result, description
                    FROM control_center_events {where}
                    ORDER BY occurred_at DESC, id DESC LIMIT ?""",
                (*parameters, bounded_limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def filter_options(self) -> dict[str, list[dict[str, str]]]:
        with closing(self._connect()) as connection:
            companies = connection.execute(
                """SELECT DISTINCT company_id, company_name FROM control_center_events
                   WHERE company_id != '' ORDER BY company_name COLLATE NOCASE LIMIT 250"""
            ).fetchall()
            sources = connection.execute(
                """SELECT DISTINCT source_id, source_name, source_type FROM control_center_events
                   WHERE source_id != '' ORDER BY source_name COLLATE NOCASE LIMIT 250"""
            ).fetchall()
            event_types = connection.execute(
                "SELECT DISTINCT event_type FROM control_center_events ORDER BY event_type LIMIT 250"
            ).fetchall()
        return {
            "companies": [
                {"id": str(row["company_id"]), "name": str(row["company_name"] or row["company_id"])}
                for row in companies
            ],
            "sources": [
                {
                    "id": str(row["source_id"]),
                    "name": str(row["source_name"] or row["source_id"]),
                    "type": str(row["source_type"]),
                }
                for row in sources
            ],
            "event_types": [{"id": str(row["event_type"]), "name": str(row["event_type"])} for row in event_types],
        }

    def count_recent_notifications(self, *, hours: int = 24) -> int:
        threshold = _utc_iso(datetime.now(timezone.utc) - timedelta(hours=max(1, min(hours, 24 * 30))))
        with closing(self._connect()) as connection:
            row = connection.execute(
                """SELECT COUNT(*) FROM control_center_events
                   WHERE occurred_at >= ? AND level IN ('WARNING', 'ERROR', 'CRITICAL')""",
                (threshold,),
            ).fetchone()
        return int(row[0]) if row else 0

