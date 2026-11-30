from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from server_node.local_config import RasServer
from control_center.settings import CenterSettings
from server_node.runtime import ServerNodeRuntime
from shared.auth import ClusterCredentials
from control_center.ui.routes import validate_credentials as validate_center_credentials
from server_node.ui.routes import validate_credentials as validate_node_credentials


class _LocalRac:
    def __init__(self) -> None:
        self.infobase_credentials: tuple[str, str] | None = None

    @staticmethod
    def list_clusters(_endpoint: str):
        return [{"cluster": "cluster-id"}]

    def list_infobases(self, _endpoint: str, _cluster: str, username: str, password: str):
        self.infobase_credentials = (username, password)
        return []


class ComponentRoleTests(unittest.TestCase):
    def test_control_center_checks_only_its_own_admin_account(self) -> None:
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            deployment_role="control_center",
            settings=CenterSettings(admin_username="center", admin_password="secret"),
        )))
        validate_center_credentials(request.app, ClusterCredentials("center", "secret"))

    def test_server_application_checks_credentials_locally_through_ras(self) -> None:
        rac = _LocalRac()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            deployment_role="server_node",
            settings=SimpleNamespace(servers=(RasServer("RAS", "127.0.0.1", 1545),)),
            rac=rac,
        )))
        validate_node_credentials(request.app, ClusterCredentials("cluster-admin", "cluster-password"))
        self.assertEqual(rac.infobase_credentials, ("cluster-admin", "cluster-password"))

    def test_server_runtime_uses_memory_credentials_without_saving_them(self) -> None:
        credentials = ClusterCredentials("memory-user", "memory-password")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = ServerNodeRuntime(
                root / "node.json",
                root,
                credentials_provider=lambda: credentials,
            )
            self.assertEqual(runtime._credentials(), ("memory-user", "memory-password"))
            self.assertFalse((root / "node.json").exists())


if __name__ == "__main__":
    unittest.main()
