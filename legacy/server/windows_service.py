"""Archived service wrapper."""
from __future__ import annotations

import os

from server.platform.paths import ServerPaths


def service_main() -> None:
    try:
        import servicemanager
        import win32event
        import win32service
        import win32serviceutil
    except ImportError as exc:
        raise SystemExit("Windows Service requires pywin32") from exc
    import uvicorn

    class ServerService(win32serviceutil.ServiceFramework):
        _svc_name_ = "1CSessionControlServer"
        _svc_display_name_ = "1C Session Control Server"
        _svc_description_ = "Central monitoring and control service for 1C sessions."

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
            paths = ServerPaths.current()
            paths.root.mkdir(parents=True, exist_ok=True)
            os.environ.setdefault("SESSION_CONTROL_CONFIG", str(paths.config))
            os.environ.setdefault("SESSION_CONTROL_DATA_DIR", str(paths.data))
            config = uvicorn.Config("app:api", host="0.0.0.0", port=8000, access_log=False, log_config=None)
            self.server = uvicorn.Server(config)
            servicemanager.LogInfoMsg("1C Session Control Server started")
            self.server.run()

    win32serviceutil.HandleCommandLine(ServerService)


if __name__ == "__main__":
    service_main()

