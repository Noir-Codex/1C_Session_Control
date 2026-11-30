from __future__ import annotations

import ctypes
import os
import sys
import tempfile
import traceback
from pathlib import Path

from client_agent.platform import current_platform


def _interactive_client() -> int:
    # The Tray is only a client of the installed service. It must never start a
    # second command-processing runtime when the service is stopped or unknown.
    from client_agent.tray import main as tray_main

    return tray_main()


def _elevate_if_needed(arguments: list[str]) -> int | None:
    if os.name != "nt":
        return None
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            return None
    except Exception:
        return None
    if getattr(sys, "frozen", False):
        executable = sys.executable
        parameters = " ".join(arguments)
    else:
        executable = sys.executable
        parameters = "-m client_agent.application " + " ".join(arguments)
    result = ctypes.windll.shell32.ShellExecuteW(None, "runas", executable, parameters, None, 1)
    return 0 if result > 32 else 1


def main() -> int:
    mode = sys.argv[1].casefold() if len(sys.argv) > 1 else ""
    if mode == "--service":
        sys.argv[:] = [sys.argv[0], *sys.argv[2:]]
        from client_agent.windows_service import service_main

        service_main()
        return 0
    if mode == "--tray":
        from client_agent.tray import main as tray_main

        return tray_main()
    if mode == "--setup":
        elevated = _elevate_if_needed(["--setup"])
        if elevated is not None:
            return elevated
        from client_agent.setup_gui import main as setup_main

        return setup_main()
    if mode == "--ui":
        page = sys.argv[2] if len(sys.argv) > 2 else "state"
        if page in {"bases", "sessions"}:
            elevated = _elevate_if_needed(["--ui", page])
            if elevated is not None:
                return elevated
        from client_agent.agent_ui import main as ui_main

        return ui_main(page)
    if mode in {"--help", "-h", "/?"}:
        return 0
    if not mode:
        return _interactive_client()

    from client_agent.main import main as command_main

    return command_main()


if __name__ == "__main__":
    try:
        exit_code = main()
    except Exception:
        platform = current_platform()
        crash_root = platform.paths.data_dir() if platform else Path(tempfile.gettempdir())
        crash_root.mkdir(parents=True, exist_ok=True)
        (crash_root / "client-startup-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        raise
    raise SystemExit(exit_code)
