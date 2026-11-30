from __future__ import annotations

import logging
import json
import os
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

from server_node.paths import config_path, data_dir
from server_node.runtime import ServerNodeRuntime
from server_node.storage import NodeConfig
from server_node.windows_service import configure_logging, local_ui_host, local_ui_url


def _health_url() -> str:
    default = local_ui_url(_local_port())
    return os.environ.get("SESSION_CONTROL_URL", default).rstrip("/") + "/health"


def _local_port() -> int:
    # The Control Center occupies port 8000 by default.  A Server Node has its
    # own local panel, so it must use a different default on a computer where
    # both applications are installed.
    return int(os.environ.get("SESSION_CONTROL_SERVER_PORT", "8010"))


def _local_server_available() -> bool:
    try:
        with urllib.request.urlopen(_health_url(), timeout=1) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return response.status == 200 and payload.get("mode") == "SELECTIVE_CONTROL"
    except (OSError, ValueError, urllib.error.URLError):
        return False


def main() -> int:
    mode = sys.argv[1].casefold() if len(sys.argv) > 1 else ""
    if mode == "--service":
        sys.argv[:] = [sys.argv[0], *sys.argv[2:]]
        from server_node.windows_service import service_main
        service_main()
        return 0
    if mode == "--setup":
        from server_node.setup_gui import main as setup_main
        return setup_main()
    if mode in {"--run", "--once"}:
        configure_logging()
        config = NodeConfig.load(config_path())
        if not config.center_url:
            raise RuntimeError("Server Node не настроен")
        runtime = ServerNodeRuntime(config_path(), data_dir())
        if mode == "--once":
            runtime.cycle()
        else:
            runtime.run()
        return 0
    if mode in {"--help", "-h", "/?"}:
        return 0

    from server_node.local_application import api
    import uvicorn

    if mode == "--console":
        uvicorn.run(api, host=local_ui_host(), port=_local_port(), access_log=False, log_config=None)
        return 0

    local_server = None
    local_thread = None
    if not _local_server_available():
        local_server = uvicorn.Server(uvicorn.Config(
            api,
            host=local_ui_host(),
            port=_local_port(),
            access_log=False,
            log_level="warning",
            log_config=None,
        ))
        local_thread = threading.Thread(target=local_server.run, name="local-server-ui", daemon=True)
        local_thread.start()
        for _ in range(600):
            if _local_server_available() or not local_thread.is_alive():
                break
            time.sleep(0.1)
    if not _local_server_available():
        raise RuntimeError("Локальная панель серверного приложения не запустилась")

    from server_node.desktop import main as desktop_main

    try:
        os.environ.setdefault("SESSION_CONTROL_URL", f"http://127.0.0.1:{_local_port()}")
        return desktop_main()
    finally:
        if local_server is not None:
            local_server.should_exit = True
        if local_thread is not None:
            local_thread.join(timeout=10)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BaseException:
        root = data_dir() if data_dir() else Path(tempfile.gettempdir())
        root.mkdir(parents=True, exist_ok=True)
        (root / "server-node-startup-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        raise
