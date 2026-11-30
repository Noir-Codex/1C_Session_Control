from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from server_node.setup_gui import SetupApi
from server_node.storage import NodeConfig


class ServerNodeSetupTests(unittest.TestCase):
    def test_first_run_saves_only_local_rac_and_ras_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            previous = os.environ.get("SESSION_CONTROL_NODE_DATA")
            os.environ["SESSION_CONTROL_NODE_DATA"] = directory
            rac = Path(directory) / "rac.exe"
            rac.write_bytes(b"")
            try:
                api = SetupApi()
                with patch("server_node.setup_gui._find_rac", return_value=rac):
                    result = api.save({
                        "rac_path": str(rac),
                        "ras_name": "Основной RAS",
                        "ras_host": "127.0.0.1",
                        "ras_port": 1545,
                    })
                config = NodeConfig.load(api.path)
                self.assertTrue(result["ok"])
                self.assertTrue(config.local_setup_complete)
                self.assertEqual(config.ras_name, "Основной RAS")
                self.assertEqual(config.center_url, "")
                self.assertFalse(config.registration_token)
            finally:
                if previous is None:
                    os.environ.pop("SESSION_CONTROL_NODE_DATA", None)
                else:
                    os.environ["SESSION_CONTROL_NODE_DATA"] = previous

    def test_normal_first_start_does_not_open_setup_wizard(self) -> None:
        from server_node import application

        with patch.object(application.sys, "argv", ["server-node"]), patch(
            "server_node.application._local_server_available", return_value=True
        ), patch("server_node.desktop.main", return_value=0) as desktop_main, patch(
            "server_node.setup_gui.main"
        ) as setup_main:
            self.assertEqual(application.main(), 0)
        desktop_main.assert_called_once()
        setup_main.assert_not_called()


if __name__ == "__main__":
    unittest.main()
