from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import json
import os
import secrets
import re
import ssl
import tomllib
from dataclasses import dataclass, replace
from ipaddress import ip_address
from pathlib import Path


class CenterConfigurationError(ValueError):
    pass


@dataclass(frozen=True)
class CenterSettings:
    log_file: Path = Path("logs/control-center.log")
    admin_username: str = "admin"
    admin_password: str = "admin"
    agent_registration_token: str = ""
    component_offline_seconds: int = 60
    bind_host: str = "127.0.0.1"
    port: int = 8000
    tls_certfile: Path | None = None
    tls_keyfile: Path | None = None

    def validate_network(self) -> None:
        host = self.bind_host.strip()
        if not host:
            raise CenterConfigurationError("адрес прослушивания не может быть пустым")
        if not 1 <= self.port <= 65535:
            raise CenterConfigurationError("порт должен быть в диапазоне 1–65535")

        cert_configured = self.tls_certfile is not None
        key_configured = self.tls_keyfile is not None
        if cert_configured != key_configured:
            raise CenterConfigurationError("для HTTPS укажите и сертификат, и закрытый ключ")
        if cert_configured and key_configured:
            if not self.tls_certfile.is_file():
                raise CenterConfigurationError(f"файл TLS-сертификата не найден: {self.tls_certfile}")
            if not self.tls_keyfile.is_file():
                raise CenterConfigurationError(f"файл TLS-ключа не найден: {self.tls_keyfile}")
        try:
            loopback = ip_address(host).is_loopback
        except ValueError:
            loopback = host.casefold() == "localhost"
        if not loopback and not (cert_configured and key_configured):
            raise CenterConfigurationError(
                "для сетевого адреса требуется HTTPS: настройте TLS-сертификат и закрытый ключ"
            )
        if host in {"0.0.0.0", "::"}:
            raise CenterConfigurationError(
                "укажите конкретное DNS-имя или IP-адрес прослушивания, а не wildcard-адрес"
            )


_WEAK_ADMIN_PASSWORDS = {"", "change-me", "changeme", "password"}
DEFAULT_ADMIN_PASSWORD = "admin"
PASSWORD_HASH_SCHEME = "pbkdf2_sha256"
PASSWORD_HASH_ITERATIONS = 600_000


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def is_password_hash(value: str) -> bool:
    parts = value.split("$")
    return len(parts) == 4 and parts[0] == PASSWORD_HASH_SCHEME and parts[1].isdigit()


def hash_admin_password(password: str, *, iterations: int = PASSWORD_HASH_ITERATIONS) -> str:
    """Return ``pbkdf2_sha256$<iterations>$<salt>$<hash>`` for storage in TOML."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{PASSWORD_HASH_SCHEME}${iterations}${_b64(salt)}${_b64(digest)}"


def verify_admin_password(supplied: str, stored: str) -> bool:
    """Check a password against a stored hash or a legacy plaintext value."""
    if is_password_hash(stored):
        _scheme, iterations, salt, expected = stored.split("$")
        try:
            digest = hashlib.pbkdf2_hmac(
                "sha256", supplied.encode("utf-8"), _unb64(salt), max(1, min(int(iterations), 10_000_000))
            )
            return hmac.compare_digest(digest, _unb64(expected))
        except (ValueError, TypeError):
            return False
    # Legacy plaintext (or an environment-supplied secret). Compare bytes:
    # compare_digest() raises TypeError for non-ASCII str values.
    return hmac.compare_digest(supplied.encode("utf-8"), stored.encode("utf-8"))


@functools.lru_cache(maxsize=32)
def _stored_password_is_weak(stored: str) -> bool:
    return any(verify_admin_password(candidate, stored) for candidate in (DEFAULT_ADMIN_PASSWORD, *_WEAK_ADMIN_PASSWORDS))


def admin_password_is_default(settings: "CenterSettings") -> bool:
    """True while the initial/weak administrator password is still in use."""
    return _stored_password_is_weak(settings.admin_password)
_PLACEHOLDER_REGISTRATION_TOKENS = {"", "change-me", "change-me-agent", "changeme"}
_LEGACY_GENERATED_ADMIN_PASSWORD = re.compile(r"[0-9a-f]{64}")


def ensure_initial_secrets(settings: CenterSettings) -> tuple[CenterSettings, bool]:
    """Migrate legacy generated admin passwords and replace shipped placeholders."""
    changes: dict[str, str] = {}
    environment_password = os.environ.get("SESSION_CONTROL_ADMIN_PASSWORD", "")
    has_environment_password = (
        bool(environment_password.strip())
        and len(environment_password) >= 12
        and environment_password.casefold() not in _WEAK_ADMIN_PASSWORDS
    )
    password = settings.admin_password
    if not password.strip() or (
        not has_environment_password
        and _LEGACY_GENERATED_ADMIN_PASSWORD.fullmatch(password) is not None
    ):
        # Empty passwords are never allowed; the historical random hex value
        # was never shown to anyone, so both fall back to the documented admin.
        password = DEFAULT_ADMIN_PASSWORD
    if not is_password_hash(password):
        # Never keep the administrator password as plaintext in the TOML file.
        changes["admin_password"] = hash_admin_password(password)
    if (
        not settings.agent_registration_token.strip()
        or len(settings.agent_registration_token) < 24
        or settings.agent_registration_token.casefold() in _PLACEHOLDER_REGISTRATION_TOKENS
    ):
        changes["agent_registration_token"] = os.urandom(32).hex()
    if not changes:
        return settings, False
    return replace(settings, **changes), True


def center_runtime_root(config_path: Path) -> Path:
    if config_path.parent.name.casefold() == "config":
        return config_path.parent.parent
    return config_path.parent


def resolve_center_path(config_path: Path, value: str | Path) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return center_runtime_root(config_path) / path


def _environment_secret(
    name: str, configured: str, placeholders: set[str], *, minimum_length: int = 12
) -> str:
    value = os.environ.get(name)
    if value and value.strip() and len(value) >= minimum_length and value.casefold() not in placeholders:
        return value
    return configured


def load_center_settings(path: Path) -> CenterSettings:
    data: dict[str, object] = {}
    if path.is_file():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise CenterConfigurationError(f"не удалось прочитать {path}: {exc}") from exc
    try:
        offline = int(data.get("component_offline_seconds", data.get("agent_offline_seconds", 60)))
        port = int(os.environ.get("SESSION_CONTROL_PORT", str(data.get("port", 8000))))
    except (TypeError, ValueError) as exc:
        raise CenterConfigurationError(
            f"некорректное числовое значение в {path} (порт или тайм-аут компонентов): {exc}"
        ) from exc
    if offline < 15:
        raise CenterConfigurationError("тайм-аут компонентов должен быть не меньше 15 секунд")
    cert_value = os.environ.get("SESSION_CONTROL_TLS_CERTFILE", str(data.get("tls_certfile", ""))).strip()
    key_value = os.environ.get("SESSION_CONTROL_TLS_KEYFILE", str(data.get("tls_keyfile", ""))).strip()
    settings = CenterSettings(
        log_file=resolve_center_path(path, str(data.get("log_file", "logs/control-center.log"))),
        admin_username=os.environ.get(
            "SESSION_CONTROL_ADMIN_USER", str(data.get("admin_username", "admin"))
        ).strip() or "admin",
        admin_password=_environment_secret(
            "SESSION_CONTROL_ADMIN_PASSWORD",
            str(data.get("admin_password", "admin")),
            _WEAK_ADMIN_PASSWORDS,
        ),
        agent_registration_token=_environment_secret(
            "SESSION_CONTROL_AGENT_REGISTRATION_TOKEN",
            str(data.get("agent_registration_token", "")),
            _PLACEHOLDER_REGISTRATION_TOKENS,
            minimum_length=24,
        ),
        component_offline_seconds=offline,
        bind_host=os.environ.get("SESSION_CONTROL_BIND_HOST", str(data.get("bind_host", "127.0.0.1"))).strip(),
        port=port,
        tls_certfile=(
            resolve_center_path(path, cert_value)
            if cert_value
            else None
        ),
        tls_keyfile=(
            resolve_center_path(path, key_value)
            if key_value
            else None
        ),
    )
    settings.validate_network()
    return settings


def save_center_settings(path: Path, settings: CenterSettings) -> None:
    def quoted(value: object) -> str:
        return json.dumps(str(value), ensure_ascii=False)

    lines = [
        "# Параметры центрального приложения 1C Session Control.",
        f"log_file = {quoted(settings.log_file)}",
        f"admin_username = {quoted(settings.admin_username)}",
        f"admin_password = {quoted(settings.admin_password if is_password_hash(settings.admin_password) else hash_admin_password(settings.admin_password))}",
        f"agent_registration_token = {quoted(settings.agent_registration_token)}",
        f"component_offline_seconds = {settings.component_offline_seconds}",
        f"bind_host = {quoted(settings.bind_host)}",
        f"port = {settings.port}",
        f"tls_certfile = {quoted(settings.tls_certfile or '')}",
        f"tls_keyfile = {quoted(settings.tls_keyfile or '')}",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
        temporary.replace(path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise CenterConfigurationError(f"не удалось записать {path}: {exc}") from exc


def initialize_center_settings(path: Path) -> CenterSettings:
    settings = load_center_settings(path)
    settings, changed = ensure_initial_secrets(settings)
    if changed or not path.is_file():
        save_center_settings(path, settings)
    return settings


def local_health_ssl_context(settings: CenterSettings) -> ssl.SSLContext | None:
    """TLS context for the loopback health probe of this Control Center instance.

    The probe connects to the configured bind address, which often differs from
    the DNS name in the certificate, so the hostname is not checked.  The chain
    is still verified: against the system store (CA-issued certificates) or
    against the configured certificate itself (self-signed certificates).
    """
    if not (settings.tls_certfile and settings.tls_keyfile):
        return None
    context = ssl.create_default_context()
    context.check_hostname = False
    try:
        context.load_verify_locations(cafile=str(settings.tls_certfile))
    except (OSError, ssl.SSLError):
        pass
    partial_chain = getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    if partial_chain:
        context.verify_flags |= partial_chain
    return context
