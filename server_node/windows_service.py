from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler

from server_node.paths import data_dir


def local_ui_host() -> str:
    """Bind the local admin panel to loopback unless an operator opts out."""
    host = os.environ.get("SESSION_CONTROL_SERVER_HOST", "127.0.0.1").strip() or "127.0.0.1"
    if host not in {"127.0.0.1", "::1", "localhost"}:
        logging.getLogger(__name__).warning(
            "Server Node UI is listening on %s; only use a trusted, protected network", host
        )
    return host


def local_ui_url(port: int) -> str:
    host = local_ui_host()
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1" if host == "0.0.0.0" else "::1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}"


def configure_logging() -> None:
    path = data_dir() / "logs" / "server-node.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        handlers=[RotatingFileHandler(path, maxBytes=10 * 1024 * 1024, backupCount=10, encoding="utf-8")],
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )


def service_main() -> None:
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil
    import uvicorn

    class ServerNodeService(win32serviceutil.ServiceFramework):
        _svc_name_ = "1CSessionControlServerNode"
        _svc_display_name_ = "1C Session Control Server Node"
        _svc_description_ = "Monitors local 1C RAS/RAC and executes Control Center commands."
        _exe_args_ = "--service"

        def __init__(self, args):
            super().__init__(args)
            self.stop_handle = win32event.CreateEvent(None, 0, 0, None)
            configure_logging()
            self.server = None

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            if self.server is not None:
                self.server.should_exit = True
            win32event.SetEvent(self.stop_handle)

        def SvcDoRun(self):
            servicemanager.LogInfoMsg("1C Session Control Server Node started")
            try:
                from server_node.local_application import api

                self.server = uvicorn.Server(uvicorn.Config(
                    api,
                    host=local_ui_host(),
                    port=int(os.environ.get("SESSION_CONTROL_SERVER_PORT", "8010")),
                    access_log=False,
                    log_config=None,
                ))
                self.server.run()
            except Exception:
                logging.exception("Критическая ошибка серверного приложения")
                raise

    run_service_command(ServerNodeService)


def run_service_command(service_class, argv: list[str] | None = None) -> None:
    """Host the service when started by the SCM, otherwise handle a command.

    The SCM launches ``exe --service`` without a command word. After
    application.main() strips ``--service`` only the program name remains, and
    HandleCommandLine would print usage and exit instead of hosting the service.
    """
    import sys

    import servicemanager
    import win32serviceutil

    arguments = sys.argv if argv is None else argv
    if len(arguments) <= 1:
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(service_class)
        servicemanager.StartServiceCtrlDispatcher()
        return
    win32serviceutil.HandleCommandLine(service_class, argv=arguments)
