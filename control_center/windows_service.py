from __future__ import annotations

import os
from pathlib import Path

from control_center.settings import load_center_settings


def service_main() -> None:
    import servicemanager
    import uvicorn
    import win32event
    import win32service
    import win32serviceutil

    class ControlCenterService(win32serviceutil.ServiceFramework):
        _svc_name_ = "1CSessionControlCenter"
        _svc_display_name_ = "1C Session Control Center"
        _svc_description_ = "Central coordinator for distributed 1C session control."
        _exe_args_ = "--service"

        def __init__(self, args):
            super().__init__(args)
            self.stop_handle = win32event.CreateEvent(None, 0, 0, None)
            self.server = None

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            if self.server:
                self.server.should_exit = True
            win32event.SetEvent(self.stop_handle)

        def SvcDoRun(self):
            try:
                self._run()
            except Exception as exc:
                # Without this the SCM only reports a generic failure; write the
                # cause (e.g. invalid TLS/config) to the Windows event log.
                servicemanager.LogErrorMsg(f"1C Session Control Center failed to start: {exc}")
                raise

        def _run(self):
            root = Path(os.environ.get("ProgramData", "C:/ProgramData")) / "1CSessionControl" / "ControlCenter"
            root.mkdir(parents=True, exist_ok=True)
            config_path = Path(os.environ.setdefault("SESSION_CONTROL_CONFIG", str(root / "config" / "config.toml")))
            os.environ.setdefault("SESSION_CONTROL_DATA_DIR", str(root / "data"))
            os.chdir(root)
            settings = load_center_settings(config_path)
            listener = {"host": settings.bind_host, "port": settings.port}
            if settings.tls_certfile and settings.tls_keyfile:
                listener["ssl_certfile"] = str(settings.tls_certfile)
                listener["ssl_keyfile"] = str(settings.tls_keyfile)
            # Pass the object (not an import string) so the frozen EXE does not
            # depend on re-importing the module by name.
            from control_center.application import api

            self.server = uvicorn.Server(uvicorn.Config(
                api, **listener,
                access_log=False, log_config=None,
            ))
            servicemanager.LogInfoMsg("1C Session Control Center started")
            self.server.run()

    run_service_command(ControlCenterService)


def run_service_command(service_class, argv: list[str] | None = None) -> None:
    """Host the service when started by the SCM, otherwise handle a command.

    The SCM launches ``exe --service`` without a command word; application.main()
    strips ``--service`` so only the program name remains. HandleCommandLine would
    then print usage and exit (error 1053) instead of hosting the service.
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
