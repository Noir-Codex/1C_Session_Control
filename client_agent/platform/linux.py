from __future__ import annotations

import os
import platform
import socket
from pathlib import Path
from typing import Any

from client_agent.platform.base import FileBaseMonitor, PathManager, PlatformServices, ProcessManager, SystemInfo


class LinuxProcessManager(ProcessManager):
    def get_1c_processes(self) -> list[dict[str, Any]]:
        return []

    def terminate_process(self, process_id: int, expected_session: dict[str, Any]) -> None:
        raise NotImplementedError("Завершение процессов 1С для Linux будет добавлено в Linux-этапе")


class LinuxFileBaseMonitor(FileBaseMonitor):
    def discover_bases(self, roots: tuple[Path, ...], sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return []


class LinuxSystemInfo(SystemInfo):
    def snapshot(self) -> dict[str, str]:
        hostname = socket.gethostname()
        return {"hostname": hostname, "ip_address": "", "os_type": "linux", "os_version": platform.platform(), "architecture": platform.machine()}


class LinuxPathManager(PathManager):
    def data_dir(self) -> Path:
        return Path(os.environ.get("SESSION_CONTROL_AGENT_DATA", "/var/lib/1c-session-control-agent"))

    def user_dir(self) -> Path:
        return Path.home() / ".config" / "1c-session-control-agent"


class LinuxPlatform(PlatformServices):
    def __init__(self) -> None:
        super().__init__(LinuxProcessManager(), LinuxFileBaseMonitor(), LinuxSystemInfo(), LinuxPathManager())

