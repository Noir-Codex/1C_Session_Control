from __future__ import annotations

import hashlib
import os
import platform
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from client_agent.platform.base import FileBaseMonitor, PathManager, PlatformServices, ProcessManager, SystemInfo


def _filebase_from_args(arguments: list[str]) -> str:
    for index, argument in enumerate(arguments):
        value = argument.strip()
        folded = value.casefold()
        if folded in {"/f", "-f"} and index + 1 < len(arguments):
            return arguments[index + 1].strip('"')
        if folded.startswith(("/f", "-f")) and len(value) > 2:
            return value[2:].strip('"= ')
    return ""


def _windows_session_id(process_id: int) -> int | None:
    try:
        import win32process

        return int(win32process.ProcessIdToSessionId(process_id))
    except Exception:
        return None


def _base_id(path: str) -> str:
    return hashlib.sha256(path.casefold().encode("utf-8")).hexdigest()[:32]


def _process_session_id(process_id: int, process_start_time: float) -> str:
    # Include process creation time so a queued command cannot target a later
    # process that reused the same PID (even when it opened the same base).
    start_marker = int(round(process_start_time * 1_000_000))
    return f"process:{process_id}:{start_marker}"


class WindowsProcessManager(ProcessManager):
    def get_1c_processes(self) -> list[dict[str, Any]]:
        try:
            import psutil
        except ImportError as exc:
            raise RuntimeError("Для мониторинга процессов требуется пакет psutil") from exc
        result: list[dict[str, Any]] = []
        for process in psutil.process_iter(["pid", "name", "cmdline", "username", "create_time"]):
            try:
                info = process.info
                executable = str(info.get("name") or "").casefold()
                if executable not in {"1cv8.exe", "1cv8c.exe", "1cv8"}:
                    continue
                path = _filebase_from_args(list(info.get("cmdline") or []))
                if not path:
                    continue
                normalized = str(Path(path).expanduser().resolve())
                process_start_time = float(info.get("create_time") or 0)
                started = datetime.fromtimestamp(process_start_time, timezone.utc).isoformat()
                result.append({
                    "session_id": _process_session_id(int(info["pid"]), process_start_time),
                    "process_id": int(info["pid"]),
                    "windows_session_id": _windows_session_id(int(info["pid"])),
                    "base_id": _base_id(normalized),
                    "base_name": Path(normalized).name or normalized,
                    "base_path": normalized,
                    "executable": str(info.get("name") or ""),
                    "process_start_time": process_start_time,
                    "user_name": str(info.get("username") or ""),
                    "application": "Тонкий клиент" if executable == "1cv8c.exe" else "Толстый клиент",
                    "started_at": started,
                })
            except (OSError, ValueError, psutil.Error):
                continue
        return result

    def terminate_process(self, process_id: int, expected_session: dict[str, Any]) -> None:
        import psutil

        process = psutil.Process(process_id)
        try:
            actual = process.as_dict(
                attrs=["pid", "name", "cmdline", "create_time"],
                ad_value=None,
            )
            actual_pid = int(actual["pid"])
            actual_name = str(actual.get("name") or "")
            executable = actual_name.casefold()
            if executable not in {"1cv8.exe", "1cv8c.exe", "1cv8"}:
                raise RuntimeError("Процесс не является клиентом 1С")
            if actual_pid != int(expected_session.get("process_id", -1)):
                raise RuntimeError("PID живого процесса не совпадает с целевым сеансом")
            if str(expected_session.get("executable", "")).casefold() != executable:
                raise RuntimeError("Исполняемый файл живого процесса изменился")

            actual_base_arg = _filebase_from_args(list(actual.get("cmdline") or []))
            if not actual_base_arg:
                raise RuntimeError("Не удалось подтвердить файловую базу живого процесса")
            actual_base_path = str(Path(actual_base_arg).expanduser().resolve())
            expected_base_path = str(expected_session.get("base_path", ""))
            if not expected_base_path or actual_base_path.casefold() != expected_base_path.casefold():
                raise RuntimeError("Путь файловой базы живого процесса изменился")
            actual_base_id = _base_id(actual_base_path)
            if actual_base_id != str(expected_session.get("base_id", "")):
                raise RuntimeError("Идентификатор файловой базы живого процесса изменился")

            expected_windows_session = expected_session.get("windows_session_id")
            if expected_windows_session is not None:
                if _windows_session_id(actual_pid) != int(expected_windows_session):
                    raise RuntimeError("Windows-сеанс живого процесса изменился")

            try:
                expected_start = float(expected_session["process_start_time"])
                actual_start = float(actual["create_time"])
            except (KeyError, TypeError, ValueError) as exc:
                raise RuntimeError("Не удалось подтвердить время запуска живого процесса") from exc
            if abs(actual_start - expected_start) > 0.01:
                raise RuntimeError("Время запуска живого процесса изменилось")
            if str(expected_session.get("session_id", "")) != _process_session_id(actual_pid, actual_start):
                raise RuntimeError("Идентификатор живого сеанса не совпадает с целью")
            if not process.is_running():
                raise RuntimeError("Живой процесс уже завершён")
        except psutil.Error as exc:
            raise RuntimeError("Не удалось подтвердить идентичность живого процесса") from exc

        process.terminate()
        try:
            process.wait(timeout=10)
        except psutil.TimeoutExpired:
            process.kill()


class WindowsFileBaseMonitor(FileBaseMonitor):
    def discover_bases(self, roots: tuple[Path, ...], sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for session in sessions:
            path = str(session.get("base_path", ""))
            if path:
                found[str(session["base_id"])] = {
                    "base_id": session["base_id"], "name": session["base_name"], "path": path, "available": True,
                }
        for root in roots:
            if not root.is_dir():
                continue
            candidates = [root] if (root / "1Cv8.1CD").is_file() else []
            try:
                candidates.extend(path.parent for path in root.glob("*/1Cv8.1CD"))
                candidates.extend(path.parent for path in root.glob("*/*/1Cv8.1CD"))
            except OSError:
                continue
            for path in candidates:
                normalized = str(path.resolve())
                base_id = hashlib.sha256(normalized.casefold().encode("utf-8")).hexdigest()[:32]
                found[base_id] = {"base_id": base_id, "name": path.name, "path": normalized, "available": True}
        return sorted(found.values(), key=lambda item: str(item["name"]).casefold())


class WindowsSystemInfo(SystemInfo):
    def snapshot(self) -> dict[str, str]:
        hostname = socket.gethostname()
        try:
            ip_address = socket.gethostbyname(hostname)
        except OSError:
            ip_address = ""
        return {
            "hostname": hostname,
            "ip_address": ip_address,
            "os_type": "windows",
            "os_version": platform.platform(),
            "architecture": platform.machine(),
        }


class WindowsPathManager(PathManager):
    def data_dir(self) -> Path:
        override = os.environ.get("SESSION_CONTROL_AGENT_DATA")
        return Path(override) if override else Path(os.environ.get("ProgramData", "C:/ProgramData")) / "1CSessionControl" / "Agent"

    def user_dir(self) -> Path:
        return Path(os.environ.get("APPDATA", self.data_dir())) / "1CSessionControl" / "Agent"


class WindowsPlatform(PlatformServices):
    def __init__(self) -> None:
        super().__init__(WindowsProcessManager(), WindowsFileBaseMonitor(), WindowsSystemInfo(), WindowsPathManager())

