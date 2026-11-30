from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from control_center.application import _center_base_url, _listener_options
from control_center.settings import (
    CenterConfigurationError,
    CenterSettings,
    ensure_initial_secrets,
    initialize_center_settings,
    is_password_hash,
    load_center_settings,
    save_center_settings,
    verify_admin_password,
)


class CenterSettingsSecurityTests(unittest.TestCase):
    def test_defaults_are_admin_admin_and_loopback_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            settings = load_center_settings(Path(directory) / "missing.toml")

        self.assertEqual(settings.bind_host, "127.0.0.1")
        self.assertEqual(settings.port, 8000)
        self.assertEqual(settings.admin_username, "admin")
        self.assertEqual(settings.admin_password, "admin")
        settings.validate_network()

    def test_first_run_keeps_admin_default_and_generates_registration_token(self) -> None:
        original = CenterSettings(
            admin_password="admin",
            agent_registration_token="CHANGE-ME-AGENT",
        )

        initialized, changed = ensure_initial_secrets(original)
        repeated, changed_again = ensure_initial_secrets(initialized)

        self.assertTrue(changed)
        self.assertFalse(changed_again)
        # admin/admin stays the documented initial login, but it is stored hashed.
        self.assertTrue(is_password_hash(initialized.admin_password))
        self.assertTrue(verify_admin_password("admin", initialized.admin_password))
        self.assertNotEqual(initialized.agent_registration_token, "CHANGE-ME-AGENT")
        self.assertEqual(repeated, initialized)

    def test_initial_credentials_are_persisted_before_listening(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            config_path = Path(directory) / "config.toml"
            config_path.write_text(
                'admin_password = "admin"\n'
                'agent_registration_token = "CHANGE-ME-AGENT"\n',
                encoding="utf-8",
            )

            first = initialize_center_settings(config_path)
            second = initialize_center_settings(config_path)

        self.assertEqual(first.admin_password, second.admin_password)
        self.assertEqual(first.agent_registration_token, second.agent_registration_token)
        self.assertTrue(is_password_hash(first.admin_password))
        self.assertTrue(verify_admin_password("admin", first.admin_password))
        self.assertNotEqual(first.agent_registration_token, "CHANGE-ME-AGENT")

    def test_weak_environment_secrets_do_not_override_persisted_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.toml"
            config_path.write_text(
                'admin_password = "persisted-strong-admin-password"\n'
                'agent_registration_token = "persisted-registration-token-value"\n',
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "SESSION_CONTROL_ADMIN_PASSWORD": "admin",
                    "SESSION_CONTROL_AGENT_REGISTRATION_TOKEN": "CHANGE-ME-AGENT",
                },
                clear=True,
            ):
                settings = load_center_settings(config_path)

        self.assertEqual(settings.admin_password, "persisted-strong-admin-password")
        self.assertEqual(settings.agent_registration_token, "persisted-registration-token-value")

    def test_public_bind_without_tls_is_rejected(self) -> None:
        with self.assertRaisesRegex(CenterConfigurationError, "HTTPS"):
            CenterSettings(bind_host="0.0.0.0").validate_network()

    def test_listener_and_ui_urls_follow_network_configuration(self) -> None:
        local = CenterSettings()
        self.assertEqual(_listener_options(local), {"host": "127.0.0.1", "port": 8000})
        self.assertEqual(_center_base_url(local), "http://127.0.0.1:8000")

        with tempfile.TemporaryDirectory() as directory:
            cert = Path(directory) / "center.crt"
            key = Path(directory) / "center.key"
            cert.write_text("test certificate", encoding="utf-8")
            key.write_text("test key", encoding="utf-8")
            remote = CenterSettings(
                bind_host="center.example.test",
                port=8443,
                tls_certfile=cert,
                tls_keyfile=key,
            )
            self.assertEqual(
                _listener_options(remote),
                {
                    "host": "center.example.test",
                    "port": 8443,
                    "ssl_certfile": str(cert),
                    "ssl_keyfile": str(key),
                },
            )
            self.assertEqual(_center_base_url(remote), "https://center.example.test:8443")

    def test_tls_requires_a_complete_pair_of_existing_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cert = Path(directory) / "center.crt"
            key = Path(directory) / "center.key"
            cert.write_text("test certificate", encoding="utf-8")
            key.write_text("test key", encoding="utf-8")

            CenterSettings(
                bind_host="center.example.test", tls_certfile=cert, tls_keyfile=key
            ).validate_network()
            with self.assertRaises(CenterConfigurationError):
                CenterSettings(bind_host="center.example.test", tls_certfile=cert).validate_network()
            with self.assertRaises(CenterConfigurationError):
                CenterSettings(
                    bind_host="center.example.test",
                    tls_certfile=Path(directory) / "missing.crt",
                    tls_keyfile=key,
                ).validate_network()

    def test_settings_resolve_relative_logs_and_tls_from_program_data_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            root = Path(directory) / "ControlCenter"
            config_path = root / "config" / "config.toml"
            config_path.parent.mkdir(parents=True)
            cert = root / "center.crt"
            key = root / "center.key"
            cert.write_text("test certificate", encoding="utf-8")
            key.write_text("test key", encoding="utf-8")
            config_path.write_text(
                'log_file = "logs/center.log"\n'
                'bind_host = "center.example.test"\n'
                'port = 8443\n'
                'tls_certfile = "center.crt"\n'
                'tls_keyfile = "center.key"\n',
                encoding="utf-8",
            )

            settings = load_center_settings(config_path)

        self.assertEqual(settings.log_file, root / "logs" / "center.log")
        self.assertEqual(settings.tls_certfile, cert)
        self.assertEqual(settings.tls_keyfile, key)
        self.assertEqual(settings.port, 8443)

    def test_network_configuration_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            root = Path(directory) / "ControlCenter"
            config_path = root / "config" / "config.toml"
            cert = root / "center.crt"
            key = root / "center.key"
            cert.parent.mkdir(parents=True)
            cert.write_text("test certificate", encoding="utf-8")
            key.write_text("test key", encoding="utf-8")
            settings = CenterSettings(
                bind_host="center.example.test",
                port=8443,
                tls_certfile=cert,
                tls_keyfile=key,
                admin_password="long-enough-test-password",
            )
            save_center_settings(config_path, settings)

            restored = load_center_settings(config_path)

        self.assertEqual(restored.bind_host, "center.example.test")
        self.assertEqual(restored.port, 8443)
        self.assertEqual(restored.tls_certfile, cert)
        self.assertEqual(restored.tls_keyfile, key)


if __name__ == "__main__":
    unittest.main()
