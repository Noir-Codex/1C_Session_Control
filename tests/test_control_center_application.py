from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class ControlCenterApplicationCliTests(unittest.TestCase):
    def test_help_exit_does_not_create_startup_error_log(self) -> None:
        project_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="control-center-cli-help-") as directory:
            runtime_root = Path(directory)
            config_path = runtime_root / "control-center.toml"
            config_path.write_text(
                'admin_username = "admin"\nadmin_password = "admin"\nport = 19976\n',
                encoding="utf-8",
            )
            data_directory = runtime_root / "data"

            environment = os.environ.copy()
            for name in tuple(environment):
                if name.startswith("SESSION_CONTROL_"):
                    environment.pop(name, None)
            environment["SESSION_CONTROL_CONFIG"] = str(config_path)
            environment["SESSION_CONTROL_DATA_DIR"] = str(data_directory)

            result = subprocess.run(
                [sys.executable, "-m", "control_center.application", "--help"],
                cwd=project_root,
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )

            startup_error_log = data_directory / "control-center-startup-error.log"
            startup_error = (
                startup_error_log.read_text(encoding="utf-8")
                if startup_error_log.exists()
                else ""
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"stdout={result.stdout!r}\nstderr={result.stderr!r}",
            )
            self.assertFalse(
                startup_error_log.exists(),
                msg=(
                    "A successful --help exit must not be recorded as a startup error; "
                    f"found {startup_error!r}"
                ),
            )


if __name__ == "__main__":
    unittest.main()
