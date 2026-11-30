"""Server Node review regressions for the local UI: RAS diagnostics and recovery."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from server_node.local_config import RasServer
from server_node.onec.rac import RacAuthError, RacConnectionError, RacError
from server_node.ui import routes
from shared.auth import ClusterCredentials


def _application(rac) -> SimpleNamespace:
    return SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(servers=(RasServer("RAS", "127.0.0.1", 1545),)),
        rac=rac,
        ras_unavailable=False,
    ))


class RasDiagnosticsTests(unittest.TestCase):
    def test_ambiguous_error_with_closed_port_is_reported_as_ras_unavailable(self) -> None:
        class Rac:
            def list_clusters(self, _endpoint):
                raise RacError("Неизвестная ошибка")

        application = _application(Rac())
        with patch.object(routes, "probe_ras_endpoint", return_value="Connection refused"):
            with self.assertRaises(RacConnectionError) as caught:
                routes.validate_credentials(application, ClusterCredentials("admin", "pw"))
        self.assertIn("ras.exe", str(caught.exception))
        self.assertIn("Учётные данные не проверялись", str(caught.exception))
        self.assertTrue(application.state.ras_unavailable)

    def test_ambiguous_error_with_open_port_is_not_masked(self) -> None:
        class Rac:
            def list_clusters(self, _endpoint):
                raise RacError("Неизвестная ошибка")

        application = _application(Rac())
        with patch.object(routes, "probe_ras_endpoint", return_value=""):
            with self.assertRaisesRegex(RacError, "Неизвестная ошибка"):
                routes.validate_credentials(application, ClusterCredentials("admin", "pw"))
        self.assertFalse(application.state.ras_unavailable)

    def test_auth_error_says_ras_is_reachable(self) -> None:
        class Rac:
            def list_clusters(self, _endpoint):
                return [{"cluster": "c1"}]

            def list_infobases(self, *_args):
                raise RacAuthError("Администратор кластера не аутентифицирован")

        application = _application(Rac())
        with self.assertRaises(RacAuthError) as caught:
            routes.validate_credentials(application, ClusterCredentials("admin", "pw"))
        self.assertIn("RAS доступен", str(caught.exception))
        self.assertFalse(application.state.ras_unavailable)


class RecoveryRacPathTests(unittest.TestCase):
    def test_anonymous_recovery_refuses_arbitrary_executable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            planted = Path(directory) / "rac.exe"
            planted.write_bytes(b"MZ")
            request = SimpleNamespace()
            with patch.object(routes, "current_credentials", return_value=None):
                with self.assertRaisesRegex(ValueError, "каталога установки 1С"):
                    routes._recovery_rac_path(request, str(planted))
            with patch.object(routes, "current_credentials", return_value=ClusterCredentials("admin", "pw")):
                self.assertEqual(routes._recovery_rac_path(request, str(planted)), planted.resolve())

    def test_anonymous_recovery_accepts_platform_installation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            rac = Path(directory) / "1cv8" / "8.3.25.1000" / "bin" / "rac.exe"
            rac.parent.mkdir(parents=True)
            rac.write_bytes(b"MZ")
            with patch.dict(os.environ, {"ProgramFiles": directory}):
                self.assertTrue(routes._trusted_rac_location(rac))
                self.assertFalse(routes._trusted_rac_location(rac.with_name("evil.exe")))


if __name__ == "__main__":
    unittest.main()
