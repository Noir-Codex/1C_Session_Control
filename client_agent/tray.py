from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

# Keep the dynamically selected Windows adapter inside frozen tray builds.
import client_agent.platform.windows as _windows_platform

from client_agent.ipc import request_service_sync
from client_agent.platform import current_platform
from client_agent.service_control import query_service_state
from client_agent.storage.config import load_json


def _age_seconds(value: str) -> float | None:
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - timestamp.astimezone(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def icon_state(status: dict, service_state: str) -> str:
    state = str(status.get("connection_state", "DISABLED")).upper()
    age = _age_seconds(str(status.get("updated_at", "")))
    monitor_interval = max(1, int(status.get("monitor_interval_seconds", 5) or 5))
    if service_state in {"stopped", "not_installed"}:
        return "offline"
    if age is None or age > max(15, monitor_interval * 3):
        return "offline"
    return {
        "ONLINE": "online",
        "WARNING": "warning",
        "ERROR": "error",
        "CONNECTING": "connecting",
        "OFFLINE": "offline",
        "DISABLED": "offline",
    }.get(state, "offline")


def exit_tray(icon) -> None:
    """Stop only the UI process; the Windows Service has its own lifecycle."""
    icon.stop()


def _launch_mode(mode: str, *args: str) -> None:
    if getattr(sys, "frozen", False):
        command = [sys.executable, f"--{mode}", *args]
    else:
        command = [sys.executable, "-m", "client_agent.application", f"--{mode}", *args]
    options: dict[str, object] = {"close_fds": True}
    if not getattr(sys, "frozen", False):
        options["cwd"] = str(Path(__file__).resolve().parents[1])
    if os.name == "nt":
        options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(command, **options)


def main() -> int:
    try:
        import pystray
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise SystemExit("Tray requires pystray and Pillow") from exc
    platform = current_platform()
    data_dir = platform.paths.data_dir()

    colors = {
        "online": "#3fb950",
        "warning": "#d29922",
        "error": "#f85149",
        "connecting": "#2f81f7",
        "offline": "#6e7681",
    }
    state_labels = {
        "online": "Подключён",
        "warning": "Предупреждение",
        "error": "Ошибка",
        "connecting": "Подключение…",
        "offline": "Нет связи",
    }

    def make_icon(color: str):
        image = Image.new("RGBA", (64, 64), "#0d1117")
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((6, 6, 58, 58), radius=12, fill="#161b22", outline=color, width=5)
        draw.text((19, 20), "1C", fill=color)
        return image

    icons = {name: make_icon(color) for name, color in colors.items()}
    tray = pystray.Icon("1CSessionControlAgent", icons["connecting"], "1C Session Control Agent")
    update_stop = threading.Event()

    def open_page(page: str, _icon=None, _item=None) -> None:
        _launch_mode("ui", page)

    def sync_now(_icon=None, _item=None) -> None:
        service_state = query_service_state()
        if service_state != "running":
            tray.notify("Служба Client Agent не запущена. Запрос синхронизации не отправлен.", "Синхронизация")
            return
        try:
            request_service_sync(data_dir)
            tray.notify("Запрос передан службе. Она обновит состояние в ближайшем цикле.", "Синхронизация")
        except OSError as exc:
            tray.notify(f"Не удалось передать запрос службе: {exc}", "Ошибка синхронизации")

    def open_log(_icon=None, _item=None) -> None:
        path = data_dir / "logs" / "agent.log"
        if not path.is_file():
            tray.notify("Журнал ещё не создан. Убедитесь, что служба Client Agent запускалась.", "Журнал агента")
            return
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)], close_fds=True)

    def open_settings(_icon=None, _item=None) -> None:
        _launch_mode("setup")

    def stop_tray(_icon=None, _item=None) -> None:
        update_stop.set()
        exit_tray(tray)

    tray.menu = pystray.Menu(
        pystray.MenuItem("Состояние", lambda icon, item: open_page("state", icon, item), default=True),
        pystray.MenuItem("Файловые базы", lambda icon, item: open_page("bases", icon, item)),
        pystray.MenuItem("Активные сеансы", lambda icon, item: open_page("sessions", icon, item)),
        pystray.MenuItem("Синхронизировать", sync_now),
        pystray.MenuItem("Открыть журнал", open_log),
        pystray.MenuItem("Настройки", open_settings),
        pystray.MenuItem("О программе", lambda icon, item: open_page("about", icon, item)),
        pystray.MenuItem("Выход из Tray", stop_tray),
    )

    def update() -> None:
        while not update_stop.wait(3):
            status = load_json(data_dir / "status.json", {})
            state = icon_state(status, query_service_state())
            tray.icon = icons[state]
            tray.title = f"1C Session Control — Client Agent · {state_labels[state]}"

    threading.Thread(target=update, name="agent-tray-state", daemon=True).start()
    tray.run()
    update_stop.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
