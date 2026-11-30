from __future__ import annotations

import os
import socket
import tempfile
import urllib.error
import urllib.request


def main() -> int:
    url = os.environ.get("SESSION_CONTROL_URL", "http://127.0.0.1:8010")
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=3) as response:
            if response.status != 200:
                raise OSError("Служба вернула ошибку")
    except (OSError, urllib.error.URLError):
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None,
            "Служба контроля не запущена. Запустите службу 1C Session Control Server и повторите.",
            "1C Session Control — Server Node",
            0x10,
        )
        return 1
    try:
        import webview
    except ImportError as exc:
        raise SystemExit("Desktop shell requires pywebview") from exc
    try:
        from server_node.paths import config_path
        from server_node.storage import NodeConfig

        node_name = NodeConfig.load(config_path()).name or socket.gethostname()
    except Exception:
        node_name = socket.gethostname()
    window = webview.create_window(
        f"1C Session Control — Server Node — {node_name}",
        url,
        width=1440,
        height=900,
        min_size=(1024, 700),
        confirm_close=True,
        text_select=True,
    )
    # Let pywebview select the native backend for the current OS. In
    # particular, Linux builds must not force the Windows-only WebView2 backend.
    # Use a private temporary profile: the default roaming AppData location
    # may be read-only for service-installed deployments, and no login state
    # needs to survive closing the local panel.
    with tempfile.TemporaryDirectory(prefix="1c-session-control-node-") as profile:
        webview.start(private_mode=True, storage_path=profile)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

