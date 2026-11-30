from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ProcessManager(ABC):
    @abstractmethod
    def get_1c_processes(self) -> list[dict[str, Any]]: ...

    @abstractmethod
    def terminate_process(self, process_id: int, expected_session: dict[str, Any]) -> None: ...


class FileBaseMonitor(ABC):
    @abstractmethod
    def discover_bases(self, roots: tuple[Path, ...], sessions: list[dict[str, Any]]) -> list[dict[str, Any]]: ...


class SystemInfo(ABC):
    @abstractmethod
    def snapshot(self) -> dict[str, str]: ...


class PathManager(ABC):
    @abstractmethod
    def data_dir(self) -> Path: ...

    @abstractmethod
    def user_dir(self) -> Path: ...


@dataclass(frozen=True)
class PlatformServices:
    processes: ProcessManager
    filebases: FileBaseMonitor
    system: SystemInfo
    paths: PathManager

