from __future__ import annotations

import ctypes
import http.cookiejar
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

from control_center import desktop


class ControlCenterDesktopTests(unittest.TestCase):
    def test_version_comparison_rejects_missing_or_malformed_versions(self) -> None:
        self.assertTrue(desktop._version_at_least("86.0.622.0", desktop._MIN_WEBVIEW2_VERSION))
        self.assertTrue(desktop._version_at_least("130.0.1", desktop._MIN_WEBVIEW2_VERSION))
        self.assertFalse(desktop._version_at_least("85.0.9999.0", desktop._MIN_WEBVIEW2_VERSION))
        self.assertFalse(desktop._version_at_least("unknown", desktop._MIN_WEBVIEW2_VERSION))

    def test_webview_storage_path_uses_local_app_data(self) -> None:
        with tempfile.TemporaryDirectory(prefix="control-center-webview-local-") as directory:
            local_app_data = Path(directory) / "local"
            expected = local_app_data / "1c-session-control" / "control-center" / "webview"
            # These cases document the Windows layout; pin the platform so the
            # test is meaningful when the suite runs on Linux as well.
            with patch.object(sys, "platform", "win32"), patch.dict(os.environ, {"LOCALAPPDATA": str(local_app_data)}):
                storage_path = desktop._webview_storage_path()

            self.assertEqual(storage_path, expected)
            self.assertTrue(storage_path.is_dir())
            probe = storage_path / "write-check.tmp"
            probe.write_text("writable", encoding="utf-8")
            probe.unlink()

    def test_webview_storage_path_falls_back_to_temp_for_missing_or_unwritable_local_app_data(self) -> None:
        with tempfile.TemporaryDirectory(prefix="control-center-webview-fallback-") as directory:
            root = Path(directory)
            temp_root = root / "temp"
            expected = temp_root / "1c-session-control" / "control-center" / "qa-user" / "webview"
            blocked_local_app_data = root / "blocked-local-app-data"
            blocked_local_app_data.write_text("not a directory", encoding="utf-8")

            for local_app_data in (None, str(blocked_local_app_data)):
                with self.subTest(local_app_data=local_app_data):
                    environment = {"TEMP": str(temp_root), "USERNAME": "qa-user"}
                    if local_app_data is not None:
                        environment["LOCALAPPDATA"] = local_app_data
                    with (
                        patch.object(sys, "platform", "win32"),
                        patch.dict(os.environ, environment, clear=False),
                        patch("getpass.getuser", return_value="qa-user"),
                        patch("tempfile.gettempdir", return_value=str(temp_root)),
                    ):
                        if local_app_data is None:
                            os.environ.pop("LOCALAPPDATA", None)
                        storage_path = desktop._webview_storage_path()

                    self.assertEqual(storage_path, expected)
                    self.assertTrue(storage_path.is_dir())
                    probe = storage_path / "write-check.tmp"
                    probe.write_text("writable", encoding="utf-8")
                    probe.unlink()

    def test_webview_storage_path_raises_clear_error_when_local_and_temp_are_unusable(self) -> None:
        with tempfile.TemporaryDirectory(prefix="control-center-webview-no-storage-") as directory:
            root = Path(directory)
            blocked_local_app_data = root / "blocked-local-app-data"
            blocked_temp = root / "blocked-temp"
            blocked_local_app_data.write_text("not a directory", encoding="utf-8")
            blocked_temp.write_text("not a directory", encoding="utf-8")
            with (
                patch.object(sys, "platform", "win32"),
                patch.dict(
                    os.environ,
                    {"LOCALAPPDATA": str(blocked_local_app_data), "TEMP": str(blocked_temp)},
                ),
                patch("getpass.getuser", return_value="qa-user"),
                patch("tempfile.gettempdir", return_value=str(blocked_temp)),
            ):
                with self.assertRaisesRegex(OSError, "(?i)pywebview"):
                    desktop._webview_storage_path()

    def test_main_shows_webview2_install_message_when_runtime_is_missing(self) -> None:
        health_response = MagicMock()
        health_response.__enter__.return_value.status = 200
        webview = types.SimpleNamespace(create_window=MagicMock(), start=MagicMock())
        user32 = MagicMock()
        browser_path = Path("C:/Browser/msedge.exe")
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(desktop.urllib.request, "urlopen", return_value=health_response),
            patch.object(desktop, "_webview2_runtime_available", return_value=False) as runtime_check,
            patch.object(desktop, "_find_modern_browser", return_value=browser_path, create=True) as find_browser,
            patch.object(desktop, "_open_browser_window", return_value=0, create=True) as open_browser,
            patch.object(ctypes, "windll", types.SimpleNamespace(user32=user32), create=True),
            patch.dict(sys.modules, {"webview": webview}),
        ):
            result = desktop.main()

        self.assertNotEqual(result, 0)
        runtime_check.assert_called_once_with()
        find_browser.assert_not_called()
        open_browser.assert_not_called()
        user32.MessageBoxW.assert_called_once()
        message = user32.MessageBoxW.call_args.args[1]
        self.assertIn("webview2 runtime", message.casefold())
        self.assertIn("установите", message.casefold())
        webview.create_window.assert_not_called()
        webview.start.assert_not_called()

    def test_main_uses_embedded_webview_when_runtime_is_available(self) -> None:
        health_response = MagicMock()
        health_response.__enter__.return_value.status = 200
        webview = types.SimpleNamespace(create_window=MagicMock(), start=MagicMock())
        storage_path = Path("C:/Users/qa/AppData/Local/1c-session-control/control-center/webview")
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(desktop.urllib.request, "urlopen", return_value=health_response),
            patch.object(desktop, "_webview2_runtime_available", return_value=True),
            patch.object(desktop, "_webview_storage_path", return_value=storage_path),
            patch.object(desktop, "_find_modern_browser", create=True) as find_browser,
            patch.object(desktop, "_open_browser_window", create=True) as open_browser,
            patch.dict(sys.modules, {"webview": webview}),
        ):
            result = desktop.main()

        self.assertEqual(result, 0)
        webview.create_window.assert_called_once_with(
            "1C Session Control — Control Center",
            "http://127.0.0.1:8000",
            width=1440,
            height=900,
            min_size=(1024, 700),
            confirm_close=True,
            text_select=True,
        )
        webview.start.assert_called_once_with(
            gui="edgechromium",
            private_mode=False,
            storage_path=str(storage_path),
        )
        find_browser.assert_not_called()
        open_browser.assert_not_called()

    def test_main_shows_native_error_when_embedded_webview_startup_fails(self) -> None:
        for failure_point in ("create_window", "start"):
            with self.subTest(failure_point=failure_point):
                health_response = MagicMock()
                health_response.__enter__.return_value.status = 200
                create_window = MagicMock()
                start = MagicMock()
                if failure_point == "create_window":
                    create_window.side_effect = RuntimeError("WebView2 window creation failed")
                else:
                    start.side_effect = RuntimeError("WebView2 startup failed")
                webview = types.SimpleNamespace(create_window=create_window, start=start)
                user32 = MagicMock()
                storage_path = Path("C:/Users/qa/AppData/Local/1c-session-control/control-center/webview")
                with self.assertLogs(desktop.log, level="ERROR"):
                    with (
                        patch.object(sys, "platform", "win32"),
                        patch.object(desktop.urllib.request, "urlopen", return_value=health_response),
                        patch.object(desktop, "_webview2_runtime_available", return_value=True),
                        patch.object(desktop, "_webview_storage_path", return_value=storage_path),
                        patch.object(desktop, "_find_modern_browser", create=True) as find_browser,
                        patch.object(desktop, "_open_browser_window", create=True) as open_browser,
                        patch.object(ctypes, "windll", types.SimpleNamespace(user32=user32), create=True),
                        patch.dict(sys.modules, {"webview": webview}),
                    ):
                        result = desktop.main()

                self.assertNotEqual(result, 0)
                user32.MessageBoxW.assert_called_once()
                message = user32.MessageBoxW.call_args.args[1]
                self.assertIn("webview2 runtime", message.casefold())
                self.assertIn("проверьте установку", message.casefold())
                find_browser.assert_not_called()
                open_browser.assert_not_called()
                create_window.assert_called_once()
                if failure_point == "create_window":
                    start.assert_not_called()
                else:
                    start.assert_called_once_with(
                        gui="edgechromium",
                        storage_path=str(storage_path),
                        private_mode=False,
                    )

    def test_webview2_runtime_reads_registry_version(self) -> None:
        class RegistryKey:
            def __init__(self, path: str) -> None:
                self.path = path

            def __enter__(self) -> RegistryKey:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

        registry = types.SimpleNamespace(
            HKEY_CURRENT_USER=1,
            HKEY_LOCAL_MACHINE=2,
            OpenKey=lambda hive, path: RegistryKey(path),
            QueryValueEx=lambda _key, _name: ("130.0.2849.68", None),
        )
        with patch.object(sys, "platform", "win32"), patch.dict(sys.modules, {"winreg": registry}):
            self.assertTrue(desktop._webview2_runtime_available())

    def test_webview2_runtime_rejects_old_or_missing_registry_runtime(self) -> None:
        class RegistryKey:
            def __enter__(self) -> RegistryKey:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

        missing_registry = types.SimpleNamespace(
            HKEY_CURRENT_USER=1,
            HKEY_LOCAL_MACHINE=2,
            OpenKey=lambda _hive, path: (_ for _ in ()).throw(OSError(path)),
            QueryValueEx=lambda _key, _name: ("85.0.0.0", None),
        )
        old_registry = types.SimpleNamespace(
            HKEY_CURRENT_USER=1,
            HKEY_LOCAL_MACHINE=2,
            OpenKey=lambda _hive, _path: RegistryKey(),
            QueryValueEx=lambda _key, _name: ("85.0.0.0", None),
        )
        with patch.object(sys, "platform", "win32"), patch.dict(sys.modules, {"winreg": missing_registry}):
            self.assertFalse(desktop._webview2_runtime_available())
        with patch.object(sys, "platform", "win32"), patch.dict(sys.modules, {"winreg": old_registry}):
            self.assertFalse(desktop._webview2_runtime_available())

    def test_main_uses_xdg_webview_profile_without_windows_runtime_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="control-center-webview-xdg-") as directory:
            xdg_data_home = Path(directory) / "xdg-data"
            expected_storage_path = xdg_data_home / "1c-session-control" / "control-center" / "webview"
            health_response = MagicMock()
            health_response.__enter__.return_value.status = 200
            webview = types.SimpleNamespace(create_window=MagicMock(), start=MagicMock())
            with (
                patch.object(sys, "platform", "linux"),
                patch.dict(os.environ, {"XDG_DATA_HOME": str(xdg_data_home)}),
                patch.object(desktop, "_webview2_runtime_available") as runtime_check,
                patch.dict(sys.modules, {"webview": webview}),
                patch.object(desktop.urllib.request, "urlopen", return_value=health_response),
            ):
                result = desktop.main()

            self.assertEqual(result, 0)
            self.assertTrue(expected_storage_path.is_absolute())
            self.assertTrue(expected_storage_path.is_dir())
            runtime_check.assert_not_called()
            webview.start.assert_called_once_with(
                gui=None,
                storage_path=str(expected_storage_path),
                private_mode=False,
            )

    def test_main_shows_not_running_message_when_health_check_fails(self) -> None:
        user32 = MagicMock()
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(desktop.urllib.request, "urlopen", side_effect=OSError("not running")),
            patch.object(ctypes, "windll", types.SimpleNamespace(user32=user32), create=True),
        ):
            result = desktop.main()

        self.assertNotEqual(result, 0)
        user32.MessageBoxW.assert_called_once()


class ControlCenterSourceHttpTests(unittest.TestCase):
    _ENVIRONMENT_KEYS = (
        "SESSION_CONTROL_CONFIG",
        "SESSION_CONTROL_DATA_DIR",
        "SESSION_CONTROL_ADMIN_USER",
        "SESSION_CONTROL_ADMIN_PASSWORD",
        "SESSION_CONTROL_AGENT_REGISTRATION_TOKEN",
        "SESSION_CONTROL_BIND_HOST",
        "SESSION_CONTROL_PORT",
        "SESSION_CONTROL_TLS_CERTFILE",
        "SESSION_CONTROL_TLS_KEYFILE",
    )

    @classmethod
    def setUpClass(cls) -> None:
        cls._old_environment = {name: os.environ.pop(name, None) for name in cls._ENVIRONMENT_KEYS}
        cls._temporary_directory = tempfile.TemporaryDirectory(prefix="control-center-http-qa-")
        root = Path(cls._temporary_directory.name)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            cls.port = listener.getsockname()[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        config_path = root / "config.toml"
        config_path.write_text(
            f'admin_username = "admin"\nadmin_password = "admin"\nport = {cls.port}\n',
            encoding="utf-8",
        )
        os.environ["SESSION_CONTROL_CONFIG"] = str(config_path)
        os.environ["SESSION_CONTROL_DATA_DIR"] = str(root / "data")

        import uvicorn
        import control_center.application as application_module

        cls._logging_patch = patch.object(application_module, "configure_logging", lambda _path: None)
        cls._logging_patch.start()

        cls._server = uvicorn.Server(uvicorn.Config(
            application_module.create_app(),
            host="127.0.0.1",
            port=cls.port,
            log_level="critical",
            access_log=False,
        ))
        cls._thread = threading.Thread(target=cls._server.run, name="control-center-http-qa", daemon=True)
        cls._thread.start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if cls._server.started:
                return
            if not cls._thread.is_alive():
                cls.tearDownClass()
                raise RuntimeError("Control Center source HTTP server exited during startup")
            time.sleep(0.05)
        cls.tearDownClass()
        raise RuntimeError("Control Center source HTTP server did not become ready")

    @classmethod
    def tearDownClass(cls) -> None:
        server = getattr(cls, "_server", None)
        thread = getattr(cls, "_thread", None)
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=10)
        logging_patch = getattr(cls, "_logging_patch", None)
        if logging_patch is not None:
            logging_patch.stop()
        temporary_directory = getattr(cls, "_temporary_directory", None)
        if temporary_directory is not None:
            temporary_directory.cleanup()
        for name, value in getattr(cls, "_old_environment", {}).items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def test_login_overview_routes_and_every_static_resource(self) -> None:
        anonymous = urllib.request.build_opener()
        with anonymous.open(self.base_url + "/", timeout=5) as response:
            self.assertEqual(response.status, 200)
            login_html = response.read()
            self.assertIn(b'body class="login-page"', login_html)

        cookies = http.cookiejar.CookieJar()
        client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies))
        body = urllib.parse.urlencode({"username": "admin", "password": "admin"}).encode("ascii")
        request = urllib.request.Request(
            self.base_url + "/login",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with client.open(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.geturl().rstrip("/"), self.base_url)
            overview_html = response.read()
            self.assertIn("Обзор".encode("utf-8"), overview_html)
            self.assertTrue(cookies)

        page_paths = (
            "/", "/nodes", "/agents", "/companies", "/sessions",
            "/infobases", "/limits", "/logs", "/settings",
        )
        for path in page_paths:
            with self.subTest(page=path), client.open(self.base_url + path, timeout=5) as response:
                content = response.read()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get_content_type(), "text/html")
                self.assertIn(b"<html", content.lower())

        static_root = Path(__file__).resolve().parents[1] / "shared" / "ui" / "static"
        static_files = sorted(path for path in static_root.rglob("*") if path.is_file())
        self.assertTrue(static_files)
        for path in static_files:
            relative = path.relative_to(static_root).as_posix()
            with self.subTest(static=relative), client.open(
                self.base_url + "/static/" + urllib.parse.quote(relative), timeout=5
            ) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), path.read_bytes())
                content_type = response.headers.get("Content-Type", "").casefold()
                if path.suffix == ".css":
                    self.assertIn("text/css", content_type)
                elif path.suffix == ".js":
                    self.assertIn("javascript", content_type)


if __name__ == "__main__":
    unittest.main()
