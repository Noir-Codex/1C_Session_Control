"""Archived server entry point superseded by control_center and server_node."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path


def _runtime_root_for_config(config_path: Path) -> Path:
    if config_path.parent.name.casefold() == "config":
        return config_path.parent.parent
    return config_path.parent


def _prepare_runtime_paths() -> None:
    if os.environ.get("SESSION_CONTROL_CONFIG"):
        return

    executable_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    candidates = [executable_dir / "config.toml", Path.cwd() / "config.toml"]
    if executable_dir.name.casefold() == "dist":
        candidates.insert(1, executable_dir.parent / "config.toml")
    program_data = Path(os.environ.get("ProgramData", "C:/ProgramData")) / "1CSessionControl" / "Server"
    candidates.append(program_data / "config" / "config.toml")

    config_path = next((path.resolve() for path in candidates if path.is_file()), None)
    if config_path is None:
        local_root = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "1CSessionControl" / "Server"
        config_path = local_root / "config" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
        shutil.copyfile(bundle_root / "config.example.toml", config_path)

    runtime_root = _runtime_root_for_config(config_path)
    os.environ["SESSION_CONTROL_CONFIG"] = str(config_path)
    os.environ.setdefault("SESSION_CONTROL_DATA_DIR", str(runtime_root / "data"))
    runtime_root.mkdir(parents=True, exist_ok=True)
    os.chdir(runtime_root)


def _health_url() -> str:
    return os.environ.get("SESSION_CONTROL_URL", "http://127.0.0.1:8000").rstrip("/") + "/health"


def _server_is_available() -> bool:
    try:
        with urllib.request.urlopen(_health_url(), timeout=1) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return response.status == 200 and payload.get("status") == "ok" and payload.get("mode") == "SELECTIVE_CONTROL"
    except (OSError, ValueError, urllib.error.URLError):
        return False


def main() -> int:
    mode = sys.argv[1].casefold() if len(sys.argv) > 1 else ""
    if mode == "--service":
        # The same binary is registered in SCM with the --service argument.
        # HandleCommandLine must then receive an empty command line so it
        # connects to the Windows Service Control Manager.
        sys.argv[:] = [sys.argv[0]]
        from server.windows_service import service_main

        service_main()
        return 0
    _prepare_runtime_paths()
    if mode == "--console":
        import uvicorn

        uvicorn.run("app:api", host="0.0.0.0", port=8000, access_log=False, log_config=None)
        return 0
    if mode in {"--help", "-h", "/?"}:
        return 0

    local_server = None
    local_thread = None
    if not _server_is_available():
        import uvicorn

        local_server = uvicorn.Server(
            uvicorn.Config(
                "app:api", host="0.0.0.0", port=8000, access_log=False, log_level="warning", log_config=None
            )
        )
        local_thread = threading.Thread(target=local_server.run, name="embedded-server", daemon=True)
        local_thread.start()
        for _ in range(300):
            if _server_is_available() or not local_thread.is_alive():
                break
            time.sleep(0.1)

    from server.desktop import main as desktop_main

    try:
        return desktop_main()
    finally:
        if local_server is not None:
            local_server.should_exit = True
        if local_thread is not None:
            local_thread.join(timeout=10)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BaseException:
        crash_root = Path(os.environ.get("SESSION_CONTROL_DATA_DIR", tempfile.gettempdir()))
        crash_root.mkdir(parents=True, exist_ok=True)
        (crash_root / "server-startup-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        raise
