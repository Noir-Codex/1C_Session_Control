from __future__ import annotations

import getpass
import logging
import os
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path


log = logging.getLogger(__name__)
_WEBVIEW2_CLIENT_ID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
_MIN_WEBVIEW2_VERSION = (86, 0, 622, 0)


def _version_at_least(version: str, minimum: tuple[int, ...]) -> bool:
    try:
        parts = tuple(int(part) for part in version.split("."))
    except (TypeError, ValueError):
        return False
    padded = parts + (0,) * max(0, len(minimum) - len(parts))
    return padded[: len(minimum)] >= minimum


def _webview2_runtime_available() -> bool:
    """Mirror pywebview's Windows runtime check without importing its MSHTML fallback."""
    if sys.platform != "win32":
        return False

    try:
        import winreg
    except ImportError:
        return False

    locations = (
        (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{_WEBVIEW2_CLIENT_ID}"),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{_WEBVIEW2_CLIENT_ID}"),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{_WEBVIEW2_CLIENT_ID}"),
    )
    for hive, subkey in locations:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                version, _ = winreg.QueryValueEx(key, "pv")
        except OSError:
            continue
        if _version_at_least(str(version), _MIN_WEBVIEW2_VERSION):
            return True
    return False


def _webview_storage_path() -> Path:
    """Return a writable, per-user pywebview data directory for this platform."""
    relative_path = Path("1c-session-control") / "control-center" / "webview"
    preferred_path: Path | None = None

    if sys.platform == "win32":
        local_data = os.environ.get("LOCALAPPDATA", "").strip()
        if local_data:
            preferred_path = Path(local_data) / relative_path
    elif sys.platform.startswith("linux"):
        xdg_data_home = os.environ.get("XDG_DATA_HOME", "").strip()
        if xdg_data_home and Path(xdg_data_home).is_absolute():
            data_root = Path(xdg_data_home)
        else:
            try:
                data_root = Path.home() / ".local" / "share"
            except (RuntimeError, OSError):
                data_root = None
        if data_root is not None:
            preferred_path = data_root / relative_path
    elif sys.platform == "darwin":
        try:
            preferred_path = Path.home() / "Library" / "Application Support" / relative_path
        except (RuntimeError, OSError):
            preferred_path = None
    else:
        try:
            preferred_path = Path.home() / ".local" / "share" / relative_path
        except (RuntimeError, OSError):
            preferred_path = None

    if preferred_path is not None:
        try:
            preferred_path.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=preferred_path):
                pass
            return preferred_path
        except OSError:
            log.warning("pywebview user data directory is not writable; falling back to TEMP.")

    try:
        user_name = getpass.getuser()
    except (ImportError, KeyError, OSError):
        user_name = os.environ.get("USERNAME") or os.environ.get("USER") or "default"
    user_name = "".join(
        character if character.isalnum() or character in "._-" else "_"
        for character in user_name
    )
    user_name = user_name.strip(". ") or "default"
    temp_path = (
        Path(tempfile.gettempdir())
        / "1c-session-control"
        / "control-center"
        / user_name
        / "webview"
    )
    try:
        temp_path.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=temp_path):
            pass
        return temp_path
    except OSError as exc:
        raise OSError("Could not create writable pywebview storage under user data or TEMP") from exc


def _show_application_message(message: str, icon: int = 0x30) -> None:
    if sys.platform != "win32":
        log.error(message)
        return
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "1C Session Control — Control Center", icon)
    except (AttributeError, OSError):
        log.error(message)


def _health_context(url: str):
    """Return the TLS context for probing the local HTTPS Control Center."""
    if not url.casefold().startswith("https://"):
        return None
    config = os.environ.get("SESSION_CONTROL_CONFIG", "").strip()
    if not config:
        return None
    try:
        from control_center.settings import load_center_settings, local_health_ssl_context

        return local_health_ssl_context(load_center_settings(Path(config)))
    except Exception:
        log.warning("Не удалось подготовить TLS-проверку локального Control Center", exc_info=True)
        return None


def main() -> int:
    url = os.environ.get("SESSION_CONTROL_URL", "http://127.0.0.1:8000").rstrip("/")
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=3, context=_health_context(url)) as response:
            if response.status != 200:
                raise OSError("Центр управления вернул ошибку")
    except (OSError, urllib.error.URLError):
        _show_application_message("Control Center не запущен.", 0x10)
        return 1

    if sys.platform == "win32" and not _webview2_runtime_available():
        message = (
            "Microsoft Edge WebView2 Runtime не установлен. "
            "Для запуска Control Center установите WebView2 Runtime через установщик приложения "
            "или установите его отдельно, затем запустите приложение снова."
        )
        log.error(message)
        _show_application_message(message)
        return 1

    try:
        import webview

        webview.create_window(
            "1C Session Control — Control Center",
            url,
            width=1440,
            height=900,
            min_size=(1024, 700),
            confirm_close=True,
            text_select=True,
        )
        webview.start(
            gui="edgechromium" if sys.platform == "win32" else None,
            storage_path=str(_webview_storage_path()),
            private_mode=False,
        )
        return 0
    except Exception:
        log.exception("Could not start the native Control Center webview window")
        if sys.platform == "win32":
            message = (
                "Не удалось запустить Control Center в Microsoft Edge WebView2. "
                "Проверьте установку WebView2 Runtime и доступ на запись к папке данных приложения, "
                "затем запустите приложение снова."
            )
        else:
            message = (
                "Не удалось запустить панель Control Center. "
                "Проверьте системные компоненты pywebview и доступ на запись к папке данных приложения."
            )
        _show_application_message(message, 0x10)
        return 1
