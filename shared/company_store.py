from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


class CompanyStoreError(ValueError):
    pass


@dataclass(frozen=True)
class AssignedInfobase:
    server_endpoint: str
    cluster_id: str
    infobase_id: str
    infobase_name: str
    source_type: str = "server_node"
    source_id: str = ""
    base_path: str = ""


@dataclass(frozen=True)
class Company:
    id: int | str
    name: str
    session_limit: int
    bases: tuple[AssignedInfobase, ...]
    node_id: str = ""
    enforcement_enabled: bool = False
    excluded_users: tuple[str, ...] = ()
    description: str = ""
    mode: str = "monitor"
    offline_policy: str = "last_policy"
    reservation_seconds: int = 300


class CompanyStore:
    LIMIT_MODES = frozenset({"monitor", "warn", "enforce"})
    OFFLINE_POLICIES = frozenset({"last_policy", "reserve", "deny_new", "monitor"})

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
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
                CREATE TABLE IF NOT EXISTS companies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    name_key TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL DEFAULT '',
                    node_id TEXT NOT NULL DEFAULT '',
                    session_limit INTEGER NOT NULL DEFAULT 0,
                    enforcement_enabled INTEGER NOT NULL DEFAULT 0,
                    excluded_users TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'monitor',
                    offline_policy TEXT NOT NULL DEFAULT 'last_policy',
                    reservation_seconds INTEGER NOT NULL DEFAULT 300,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS company_bases (
                    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    source_type TEXT NOT NULL DEFAULT 'server_node',
                    source_id TEXT NOT NULL DEFAULT '',
                    server_endpoint TEXT NOT NULL,
                    cluster_id TEXT NOT NULL,
                    infobase_id TEXT NOT NULL,
                    infobase_name TEXT NOT NULL,
                    base_path TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (company_id, server_endpoint, cluster_id, infobase_id),
                    UNIQUE (server_endpoint, cluster_id, infobase_id)
                );
                """
            )
            columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(companies)")}
            if "description" not in columns:
                connection.execute("ALTER TABLE companies ADD COLUMN description TEXT NOT NULL DEFAULT ''")
            if "session_limit" not in columns:
                connection.execute("ALTER TABLE companies ADD COLUMN session_limit INTEGER NOT NULL DEFAULT 0")
            if "node_id" not in columns:
                connection.execute("ALTER TABLE companies ADD COLUMN node_id TEXT NOT NULL DEFAULT ''")
            # Existing centralized companies predate the explicit node column.
            # Their stored endpoint already has the form ``node_id::ras:port``;
            # retain that ownership when it can be determined unambiguously.
            legacy_rows = connection.execute(
                """SELECT b.company_id, b.server_endpoint
                   FROM company_bases AS b JOIN companies AS c ON c.id = b.company_id
                   WHERE c.node_id = ''"""
            ).fetchall()
            node_ids: dict[int, set[str]] = {}
            for row in legacy_rows:
                endpoint = str(row["server_endpoint"])
                if "::" in endpoint:
                    node_ids.setdefault(int(row["company_id"]), set()).add(endpoint.split("::", 1)[0])
            for company_id, values in node_ids.items():
                if len(values) == 1:
                    connection.execute(
                        "UPDATE companies SET node_id = ? WHERE id = ?",
                        (next(iter(values)), company_id),
                    )
            if "enforcement_enabled" not in columns:
                connection.execute("ALTER TABLE companies ADD COLUMN enforcement_enabled INTEGER NOT NULL DEFAULT 0")
            if "excluded_users" not in columns:
                connection.execute("ALTER TABLE companies ADD COLUMN excluded_users TEXT NOT NULL DEFAULT ''")
            if "mode" not in columns:
                connection.execute("ALTER TABLE companies ADD COLUMN mode TEXT NOT NULL DEFAULT 'monitor'")
                connection.execute(
                    "UPDATE companies SET mode = CASE WHEN enforcement_enabled = 1 THEN 'enforce' ELSE 'monitor' END"
                )
            if "offline_policy" not in columns:
                connection.execute("ALTER TABLE companies ADD COLUMN offline_policy TEXT NOT NULL DEFAULT 'last_policy'")
            if "reservation_seconds" not in columns:
                connection.execute("ALTER TABLE companies ADD COLUMN reservation_seconds INTEGER NOT NULL DEFAULT 300")

            base_columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info(company_bases)")}
            if "source_type" not in base_columns:
                connection.execute("ALTER TABLE company_bases ADD COLUMN source_type TEXT NOT NULL DEFAULT 'server_node'")
            if "source_id" not in base_columns:
                connection.execute("ALTER TABLE company_bases ADD COLUMN source_id TEXT NOT NULL DEFAULT ''")
            if "base_path" not in base_columns:
                connection.execute("ALTER TABLE company_bases ADD COLUMN base_path TEXT NOT NULL DEFAULT ''")
            connection.execute(
                """UPDATE company_bases SET source_id = substr(server_endpoint, 1, instr(server_endpoint, '::') - 1)
                   WHERE source_type = 'server_node' AND source_id = '' AND instr(server_endpoint, '::') > 0"""
            )

    def create_company(
        self,
        name: str,
        node_id: str = "",
        bases: Iterable[AssignedInfobase] = (),
        *,
        description: str = "",
        session_limit: int = 0,
        mode: str = "monitor",
        offline_policy: str = "last_policy",
        reservation_seconds: int = 300,
    ) -> int:
        clean_name = " ".join(name.split())
        if not clean_name:
            raise CompanyStoreError("Введите название компании")
        if len(clean_name) > 120:
            raise CompanyStoreError("Название компании не должно превышать 120 символов")
        clean_description = " ".join(description.split())
        if len(clean_description) > 1000:
            raise CompanyStoreError("Описание компании не должно превышать 1000 символов")
        self._validate_limit(session_limit)
        self._validate_policy(mode, offline_policy, reservation_seconds)
        clean_node_id = node_id.strip()
        selected = tuple(bases)
        if clean_node_id:
            owner_prefix = f"{clean_node_id}::"
            if any(not base.server_endpoint.startswith(owner_prefix) for base in selected):
                raise CompanyStoreError("Все базы компании должны принадлежать выбранному Server Node")
        try:
            with closing(self._connect()) as connection, connection:
                cursor = connection.execute(
                    """INSERT INTO companies
                       (name, name_key, description, node_id, session_limit, enforcement_enabled,
                        mode, offline_policy, reservation_seconds, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        clean_name, clean_name.casefold(), clean_description, clean_node_id, int(session_limit),
                        int(mode == "enforce"), mode, offline_policy, int(reservation_seconds),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
                company_id = int(cursor.lastrowid)
                connection.executemany(
                    """INSERT INTO company_bases
                       (company_id, source_type, source_id, server_endpoint, cluster_id, infobase_id, infobase_name, base_path)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            company_id, base.source_type, base.source_id, base.server_endpoint,
                            base.cluster_id, base.infobase_id, base.infobase_name, base.base_path,
                        )
                        for base in selected
                    ],
                )
                return company_id
        except sqlite3.IntegrityError as exc:
            if "companies.name_key" in str(exc):
                raise CompanyStoreError("Компания с таким названием уже существует") from exc
            raise CompanyStoreError("Одна из баз уже прикреплена к другой компании") from exc

    def delete_company(self, company_id: int) -> None:
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute("DELETE FROM companies WHERE id = ?", (company_id,))
            if cursor.rowcount == 0:
                raise CompanyStoreError("Компания не найдена")

    @staticmethod
    def _validate_limit(session_limit: int) -> None:
        if session_limit < 0:
            raise CompanyStoreError("Лимит сеансов не может быть отрицательным")
        if session_limit > 1_000_000:
            raise CompanyStoreError("Лимит сеансов слишком большой")

    @classmethod
    def _validate_policy(cls, mode: str, offline_policy: str, reservation_seconds: int) -> None:
        if mode not in cls.LIMIT_MODES:
            raise CompanyStoreError("Неизвестный режим лимита компании")
        if offline_policy not in cls.OFFLINE_POLICIES:
            raise CompanyStoreError("Неизвестная политика работы без связи")
        if int(reservation_seconds) < 0 or int(reservation_seconds) > 31_536_000:
            raise CompanyStoreError("Время резерва должно быть от 0 до 365 дней")

    def update_session_limit(self, company_id: int, session_limit: int) -> None:
        self._validate_limit(session_limit)
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                "UPDATE companies SET session_limit = ? WHERE id = ?", (session_limit, company_id)
            )
            if cursor.rowcount == 0:
                raise CompanyStoreError("Компания не найдена")

    def update_control_settings(
        self,
        company_id: int,
        session_limit: int,
        enforcement_enabled: bool,
        excluded_users: str,
        *,
        mode: str | None = None,
        offline_policy: str | None = None,
        reservation_seconds: int | None = None,
    ) -> None:
        self._validate_limit(session_limit)
        users: list[str] = []
        seen: set[str] = set()
        values = excluded_users.replace(";", ",").replace("\r", "\n").replace("\n", ",")
        for value in values.split(","):
            clean = " ".join(value.split())
            key = clean.casefold()
            if clean and key not in seen:
                seen.add(key)
                users.append(clean)
        if len(users) > 200:
            raise CompanyStoreError("Слишком много исключённых пользователей")
        with closing(self._connect()) as connection:
            current = connection.execute(
                "SELECT mode, offline_policy, reservation_seconds FROM companies WHERE id = ?",
                (company_id,),
            ).fetchone()
        if current is None:
            raise CompanyStoreError("Компания не найдена")
        selected_mode = mode or ("enforce" if enforcement_enabled else "monitor")
        selected_offline_policy = offline_policy or str(current["offline_policy"])
        selected_reservation = int(
            reservation_seconds if reservation_seconds is not None else current["reservation_seconds"]
        )
        self._validate_policy(selected_mode, selected_offline_policy, selected_reservation)
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """UPDATE companies
                   SET session_limit = ?, enforcement_enabled = ?, excluded_users = ?, mode = ?,
                       offline_policy = ?, reservation_seconds = ?
                   WHERE id = ?""",
                (
                    session_limit, int(selected_mode == "enforce"), "\n".join(users), selected_mode,
                    selected_offline_policy, selected_reservation, company_id,
                ),
            )
            if cursor.rowcount == 0:
                raise CompanyStoreError("Компания не найдена")

    def update_company_details(self, company_id: int, name: str, description: str = "") -> None:
        clean_name = " ".join(name.split())
        clean_description = " ".join(description.split())
        if not clean_name:
            raise CompanyStoreError("Введите название компании")
        if len(clean_name) > 120:
            raise CompanyStoreError("Название компании не должно превышать 120 символов")
        if len(clean_description) > 1000:
            raise CompanyStoreError("Описание компании не должно превышать 1000 символов")
        try:
            with closing(self._connect()) as connection, connection:
                cursor = connection.execute(
                    "UPDATE companies SET name = ?, name_key = ?, description = ? WHERE id = ?",
                    (clean_name, clean_name.casefold(), clean_description, company_id),
                )
                if cursor.rowcount == 0:
                    raise CompanyStoreError("Компания не найдена")
        except sqlite3.IntegrityError as exc:
            raise CompanyStoreError("Компания с таким названием уже существует") from exc

    def replace_bases(self, company_id: int, bases: Iterable[AssignedInfobase]) -> None:
        selected = tuple(bases)
        try:
            with closing(self._connect()) as connection, connection:
                exists = connection.execute("SELECT 1 FROM companies WHERE id = ?", (company_id,)).fetchone()
                if exists is None:
                    raise CompanyStoreError("Компания не найдена")
                connection.execute("DELETE FROM company_bases WHERE company_id = ?", (company_id,))
                connection.executemany(
                    """INSERT INTO company_bases
                       (company_id, source_type, source_id, server_endpoint, cluster_id, infobase_id, infobase_name, base_path)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            company_id, b.source_type, b.source_id, b.server_endpoint,
                            b.cluster_id, b.infobase_id, b.infobase_name, b.base_path,
                        )
                        for b in selected
                    ],
                )
        except sqlite3.IntegrityError as exc:
            raise CompanyStoreError("Одна из баз уже прикреплена к другой компании") from exc

    def list_companies(self) -> tuple[Company, ...]:
        with closing(self._connect()) as connection, connection:
            company_rows = connection.execute(
                """SELECT id, name, description, node_id, session_limit, enforcement_enabled, excluded_users,
                          mode, offline_policy, reservation_seconds
                   FROM companies ORDER BY name_key"""
            ).fetchall()
            base_rows = connection.execute(
                """SELECT company_id, source_type, source_id, server_endpoint, cluster_id, infobase_id,
                          infobase_name, base_path
                   FROM company_bases ORDER BY infobase_name"""
            ).fetchall()
        bases_by_company: dict[int, list[AssignedInfobase]] = {}
        for row in base_rows:
            bases_by_company.setdefault(int(row["company_id"]), []).append(
                AssignedInfobase(
                    server_endpoint=str(row["server_endpoint"]),
                    cluster_id=str(row["cluster_id"]),
                    infobase_id=str(row["infobase_id"]),
                    infobase_name=str(row["infobase_name"]),
                    source_type=str(row["source_type"]),
                    source_id=str(row["source_id"]),
                    base_path=str(row["base_path"]),
                )
            )
        return tuple(
            Company(
                id=int(row["id"]),
                name=str(row["name"]),
                description=str(row["description"]),
                node_id=str(row["node_id"]),
                session_limit=int(row["session_limit"]),
                bases=tuple(bases_by_company.get(int(row["id"]), [])),
                enforcement_enabled=bool(row["enforcement_enabled"]),
                excluded_users=tuple(v for v in str(row["excluded_users"]).splitlines() if v),
                mode=str(row["mode"]),
                offline_policy=str(row["offline_policy"]),
                reservation_seconds=int(row["reservation_seconds"]),
            )
            for row in company_rows
        )
