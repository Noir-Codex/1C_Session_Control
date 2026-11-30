from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from shared.company_store import AssignedInfobase, CompanyStore, CompanyStoreError


class CompanyPolicyTests(unittest.TestCase):
    def test_central_company_can_bind_multiple_source_types_and_store_policy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = CompanyStore(Path(directory) / "companies.db")
            company_id = store.create_company(
                "БАМ",
                bases=(
                    AssignedInfobase(
                        "node-01::10.0.0.1:1545", "cluster-1", "server-base", "Бухгалтерия",
                        source_type="server_node", source_id="node-01",
                    ),
                    AssignedInfobase(
                        "agent::pc-01", "", "file-base", "Касса",
                        source_type="client_agent", source_id="pc-01", base_path="C:/1C/Kassa",
                    ),
                ),
                description="Группа компаний",
                session_limit=10,
                mode="enforce",
                offline_policy="reserve",
                reservation_seconds=900,
            )

            company = store.list_companies()[0]
            self.assertEqual(company.id, company_id)
            self.assertEqual(company.description, "Группа компаний")
            self.assertEqual(company.mode, "enforce")
            self.assertTrue(company.enforcement_enabled)
            self.assertEqual(company.offline_policy, "reserve")
            self.assertEqual(company.reservation_seconds, 900)
            self.assertEqual({base.source_type for base in company.bases}, {"server_node", "client_agent"})
            client_base = next(base for base in company.bases if base.source_type == "client_agent")
            self.assertEqual(client_base.source_id, "pc-01")
            self.assertEqual(client_base.base_path, "C:/1C/Kassa")

    def test_legacy_control_settings_still_map_to_modes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = CompanyStore(Path(directory) / "companies.db")
            company_id = store.create_company("Компания")

            store.update_control_settings(company_id, 5, True, "Service")
            company = store.list_companies()[0]
            self.assertEqual(company.mode, "enforce")
            self.assertEqual(company.excluded_users, ("Service",))

            store.update_control_settings(company_id, 5, False, "Service", mode="warn")
            company = store.list_companies()[0]
            self.assertEqual(company.mode, "warn")
            self.assertFalse(company.enforcement_enabled)

    def test_company_policy_validation_and_legacy_schema_migration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.db"
            with sqlite3.connect(path) as connection:
                connection.executescript(
                    """
                    CREATE TABLE companies (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        name_key TEXT NOT NULL UNIQUE,
                        node_id TEXT NOT NULL DEFAULT '',
                        session_limit INTEGER NOT NULL DEFAULT 0,
                        enforcement_enabled INTEGER NOT NULL DEFAULT 0,
                        excluded_users TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE company_bases (
                        company_id INTEGER NOT NULL,
                        server_endpoint TEXT NOT NULL,
                        cluster_id TEXT NOT NULL,
                        infobase_id TEXT NOT NULL,
                        infobase_name TEXT NOT NULL,
                        PRIMARY KEY(company_id, server_endpoint, cluster_id, infobase_id),
                        UNIQUE(server_endpoint, cluster_id, infobase_id)
                    );
                    INSERT INTO companies(name, name_key, session_limit, enforcement_enabled, created_at)
                    VALUES ('Старая', 'старая', 4, 1, '2026-01-01T00:00:00+00:00');
                    INSERT INTO company_bases(company_id, server_endpoint, cluster_id, infobase_id, infobase_name)
                    VALUES (1, 'node-01::10.0.0.1:1545', 'cluster-1', 'base-1', 'База');
                    """
                )
            connection.close()

            store = CompanyStore(path)
            company = store.list_companies()[0]
            self.assertEqual(company.mode, "enforce")
            self.assertEqual(company.bases[0].source_id, "node-01")
            self.assertEqual(company.bases[0].source_type, "server_node")

            with self.assertRaises(CompanyStoreError):
                store.update_control_settings(1, 4, True, "", mode="unknown")
            with self.assertRaises(CompanyStoreError):
                store.update_control_settings(1, 4, True, "", offline_policy="unknown")
            with self.assertRaises(CompanyStoreError):
                store.update_control_settings(1, 4, True, "", reservation_seconds=31_536_001)


if __name__ == "__main__":
    unittest.main()
