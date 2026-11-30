from __future__ import annotations

import os
from pathlib import Path


def data_dir() -> Path:
    override = os.environ.get("SESSION_CONTROL_NODE_DATA")
    return Path(override) if override else Path(os.environ.get("ProgramData", "C:/ProgramData")) / "1CSessionControl" / "ServerNode"


def config_path() -> Path:
    return data_dir() / "config" / "node.json"
