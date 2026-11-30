from __future__ import annotations

# Keep the dynamically selected Windows adapter inside frozen service builds.
import client_agent.platform.windows as _windows_platform

import logging

from client_agent.core.runtime import AgentRuntime
from client_agent.main import configure_logging
from client_agent.platform import current_platform


def service_main() -> None:
    try:
        import servicemanager
        import win32event
        import win32service
        import win32serviceutil
    except ImportError as exc:
        raise SystemExit("Windows Service requires pywin32") from exc

    class AgentService(win32serviceutil.ServiceFramework):
        _svc_name_ = "1CSessionControlAgent"
        _svc_display_name_ = "1C Session Control Agent"
        _svc_description_ = "Monitors local 1C file-base sessions and communicates with the central server."
        _exe_args_ = "--service"

        def __init__(self, args):
            super().__init__(args)
            self.stop_handle = win32event.CreateEvent(None, 0, 0, None)
            self.platform = current_platform()
            data_dir = self.platform.paths.data_dir()
            configure_logging(data_dir / "logs" / "agent.log")
            self.runtime = AgentRuntime(
                self.platform,
                data_dir / "config" / "agent.json",
                service_mode=True,
            )

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            self.runtime.stop()
            win32event.SetEvent(self.stop_handle)

        def SvcDoRun(self):
            servicemanager.LogInfoMsg("1C Session Control Agent started")
            try:
                self.runtime.run()
            except Exception:
                logging.exception("Критическая ошибка службы агента")
                raise

    win32serviceutil.HandleCommandLine(AgentService)


if __name__ == "__main__":
    service_main()

