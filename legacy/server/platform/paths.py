"""Archived path helpers."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ServerPaths:
    root: Path

    @classmethod
    def current(cls) -> "ServerPaths":
        override = os.environ.get("SESSION_CONTROL_HOME")
        if override:
            return cls(Path(override))
        if os.name == "nt":
            return cls(Path(os.environ.get("ProgramData", "C:/ProgramData")) / "1CSessionControl" / "Server")
        return cls(Path("/var/lib/1c-session-control-server"))

    @property
    def config(self) -> Path: return self.root / "config" / "config.toml"

    @property
    def data(self) -> Path: return self.root / "data"

    @property
    def logs(self) -> Path: return self.root / "logs"

