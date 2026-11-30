from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from client_agent.storage.secrets import protect, unprotect


@dataclass
class AgentConfig:
    agent_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    name: str = ""
    server_url: str = ""
    registration_token: str = ""
    agent_token: str = ""
    heartbeat_interval: int = 15
    monitor_interval_seconds: int = 5
    base_roots: list[str] = field(default_factory=list)
    auto_discover_bases: bool = True
    auto_reconnect: bool = True
    start_with_windows: bool = True
    verify_tls: bool = True

    def __post_init__(self) -> None:
        self.heartbeat_interval = _bounded_int(self.heartbeat_interval, default=15, minimum=5, maximum=300)
        self.monitor_interval_seconds = _bounded_int(
            self.monitor_interval_seconds, default=5, minimum=1, maximum=300
        )
        roots: list[str] = []
        seen: set[str] = set()
        configured_roots = (
            self.base_roots.splitlines()
            if isinstance(self.base_roots, str)
            else self.base_roots
            if isinstance(self.base_roots, (list, tuple))
            else []
        )
        for raw_root in configured_roots:
            root = str(raw_root).strip()
            key = root.casefold()
            if root and key not in seen:
                seen.add(key)
                roots.append(root)
        self.base_roots = roots
        self.auto_discover_bases = _as_bool(self.auto_discover_bases, True)
        self.auto_reconnect = _as_bool(self.auto_reconnect, True)
        self.start_with_windows = _as_bool(self.start_with_windows, True)
        self.verify_tls = _as_bool(self.verify_tls, True)

    @classmethod
    def load(cls, path: Path) -> "AgentConfig":
        if not path.is_file():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return cls()
        known = {name for name in cls.__dataclass_fields__}
        values = {key: value for key, value in data.items() if key in known}
        for key in ("registration_token", "agent_token"):
            values[key] = unprotect(str(values.get(key, "")))
        return cls(**values)

    def save(self, path: Path) -> None:
        values = asdict(self)
        values["registration_token"] = protect(self.registration_token)
        values["agent_token"] = protect(self.agent_token)
        _save_private_text(path, json.dumps(values, ensure_ascii=False, indent=2))


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        normalized = value.strip().casefold()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off", ""}:
            return False
    return default


def restrict_windows_private_file(path: Path) -> None:
    """Keep protected local configuration and per-user monitoring details private."""
    try:
        import ntsecuritycon
        import win32security
    except ImportError as exc:
        raise RuntimeError("Для защиты настроек Windows требуется pywin32") from exc
    system_sid = win32security.CreateWellKnownSid(win32security.WinLocalSystemSid, None)
    admins_sid = win32security.CreateWellKnownSid(win32security.WinBuiltinAdministratorsSid, None)
    dacl = win32security.ACL()
    dacl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, system_sid)
    dacl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, admins_sid)
    descriptor = win32security.SECURITY_DESCRIPTOR()
    descriptor.SetSecurityDescriptorDacl(1, dacl, 0)
    # ProgramData's parent directory may grant Users read access. Protect this
    # DACL so inherited ACEs cannot expose DPAPI machine-scope tokens or session
    # details to interactive users.
    descriptor.SetSecurityDescriptorControl(
        win32security.SE_DACL_PROTECTED,
        win32security.SE_DACL_PROTECTED,
    )
    protected_dacl = getattr(win32security, "PROTECTED_DACL_SECURITY_INFORMATION", 0x80000000)
    win32security.SetFileSecurity(
        str(path),
        win32security.DACL_SECURITY_INFORMATION | protected_dacl,
        descriptor,
    )


def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def save_private_json(path: Path, value: Any) -> None:
    _save_private_text(path, json.dumps(value, ensure_ascii=False, indent=2))


def _save_private_text(path: Path, contents: str) -> None:
    """Atomically write private data after securing the empty temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}-",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        os.close(descriptor)
        descriptor = -1
        if os.name == "nt":
            restrict_windows_private_file(temporary)
        else:
            os.chmod(temporary, 0o600)
        with temporary.open("w", encoding="utf-8") as private_file:
            private_file.write(contents)
            private_file.flush()
            os.fsync(private_file.fileno())
        os.replace(temporary, path)
        if os.name == "nt":
            restrict_windows_private_file(path)
        else:
            path.chmod(0o600)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass

