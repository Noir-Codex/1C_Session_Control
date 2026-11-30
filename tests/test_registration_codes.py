from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from control_center.registration import RegistrationCodeStore


class RegistrationCodeTests(unittest.TestCase):
    def test_code_is_one_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = RegistrationCodeStore(Path(directory) / "state.db")
            _code_id, code, _expires = store.create("server_node", 30)
            self.assertTrue(store.consume("server_node", code))
            self.assertFalse(store.consume("server_node", code))

    def test_canceled_and_expired_codes_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "state.db"
            store = RegistrationCodeStore(database)
            code_id, code, _expires = store.create("server_node", 30)
            self.assertTrue(store.cancel(code_id))
            self.assertFalse(store.consume("server_node", code))

            _expired_id, expired, _expires = store.create("server_node", 30)
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute(
                    "UPDATE registration_codes SET expires_at = '2000-01-01T00:00:00+00:00' WHERE code_hash = ?",
                    (__import__("hashlib").sha256(expired.encode()).hexdigest(),),
                )
            self.assertFalse(store.consume("server_node", expired))


if __name__ == "__main__":
    unittest.main()

