from __future__ import annotations

import os

from client_agent.platform.base import PlatformServices


def current_platform() -> PlatformServices:
    if os.name == "nt":
        from client_agent.platform.windows import WindowsPlatform
        return WindowsPlatform()
    from client_agent.platform.linux import LinuxPlatform
    return LinuxPlatform()

