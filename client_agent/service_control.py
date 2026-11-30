from __future__ import annotations

import os
from typing import Literal


SERVICE_NAME = "1CSessionControlAgent"
TRAY_RUN_VALUE = "1CSessionControlClientAgentTray"
ServiceState = Literal["running", "stopped", "not_installed", "unknown"]


def _winerror(exc: Exception) -> int | None:
    code = getattr(exc, "winerror", None)
    if code is not None:
        return int(code)
    args = getattr(exc, "args", ())
    return int(args[0]) if args and isinstance(args[0], int) else None


def query_service_state() -> ServiceState:
    try:
        import win32service
        import win32serviceutil
    except ImportError:
        return "unknown"
    try:
        state = win32serviceutil.QueryServiceStatus(SERVICE_NAME)[1]
    except Exception as exc:
        if _winerror(exc) == 1060:
            return "not_installed"
        return "unknown"
    return "running" if state == win32service.SERVICE_RUNNING else "stopped"


def is_service_running() -> bool:
    return query_service_state() == "running"


def is_user_admin() -> bool:
    if os.name != "nt":
        return True
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def set_service_startup(enabled: bool) -> bool:
    """Set automatic/manual startup; return False when the service is not installed."""
    try:
        import win32service
    except ImportError:
        return False

    manager = None
    service = None
    try:
        manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
        try:
            service = win32service.OpenService(
                manager, SERVICE_NAME, win32service.SERVICE_CHANGE_CONFIG
            )
        except Exception as exc:
            if _winerror(exc) == 1060:
                return False
            raise
        start_type = win32service.SERVICE_AUTO_START if enabled else win32service.SERVICE_DEMAND_START
        win32service.ChangeServiceConfig(
            service,
            win32service.SERVICE_NO_CHANGE,
            start_type,
            win32service.SERVICE_NO_CHANGE,
            None,
            None,
            0,
            None,
            None,
            None,
            None,
        )
        return True
    except Exception as exc:
        raise RuntimeError(f"Не удалось изменить автозапуск службы: {exc}") from exc
    finally:
        if service is not None:
            win32service.CloseServiceHandle(service)
        if manager is not None:
            win32service.CloseServiceHandle(manager)


def set_tray_startup(enabled: bool, executable: str) -> None:
    """Keep the user Tray autostart aligned with the service startup preference."""
    if os.name != "nt":
        return
    import winreg

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE,
        key_path,
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        if enabled:
            command = f'"{executable}" --tray'
            winreg.SetValueEx(key, TRAY_RUN_VALUE, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, TRAY_RUN_VALUE)
            except FileNotFoundError:
                pass
