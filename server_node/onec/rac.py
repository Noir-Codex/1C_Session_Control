from __future__ import annotations

import logging
import os
import re
import socket
import subprocess
from pathlib import Path
from typing import Sequence

from server_node.onec.parser import decode_windows_output, parse_records

log = logging.getLogger(__name__)


def _windows_process_options() -> dict[str, object]:
    """Run console utilities without flashing a terminal window on Windows."""
    if os.name != "nt":
        return {}

    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {
        "creationflags": subprocess.CREATE_NO_WINDOW,
        "startupinfo": startupinfo,
    }


class RacError(RuntimeError):
    """Base RAC failure. Messages never contain secrets from the command line."""


class RacConnectionError(RacError):
    """RAS endpoint is unreachable or did not answer (transport problem)."""


class RacTimeoutError(RacConnectionError):
    """rac.exe did not finish within the configured timeout."""


class RacAuthError(RacError):
    """RAS answered but rejected the cluster administrator credentials."""


# WinSock codes: refused, timed out, host/net unreachable, host not found.
_SOCKET_CODES = re.compile(r"\b(?:10061|10060|10065|10051|11001|11004)\b")
_CONNECTION_MARKERS = (
    "connection refused", "actively refused", "connection timed out",
    "no connection could be made", "network access", "host is unreachable",
    "name or service not known", "could not resolve",
    "подключение не установлено", "конечный компьютер отверг",
    "время ожидания истекло", "превышен интервал ожидания",
    "ошибка сетевого доступа", "сетевого доступа к серверу",
    "ошибка соединения с сервером", "не удается установить соединение",
)
_AUTH_MARKERS = (
    "не аутентифицирован", "not authenticated", "недостаточно прав",
    "insufficient rights", "неправильное имя", "неверное имя",
    "неправильный пароль", "неверный пароль", "invalid password",
    "wrong password", "authentication failed", "ошибка аутентификации",
)


def classify_rac_message(message: str) -> type[RacError]:
    """Map RAC/OS error text to a transport, authentication or generic error."""
    normalized = message.casefold()
    if any(marker in normalized for marker in _AUTH_MARKERS):
        return RacAuthError
    if _SOCKET_CODES.search(normalized) or any(marker in normalized for marker in _CONNECTION_MARKERS):
        return RacConnectionError
    return RacError


def split_endpoint(endpoint: str) -> tuple[str, int] | None:
    """Return (host, port) for ``host:port`` / ``[ipv6]:port`` endpoints."""
    value = endpoint.strip()
    if value.startswith("["):
        host, _, rest = value[1:].partition("]")
        port_text = rest[1:] if rest.startswith(":") else ""
    else:
        host, _, port_text = value.rpartition(":")
    try:
        port = int(port_text)
    except ValueError:
        return None
    if not host or not 1 <= port <= 65535:
        return None
    return host, port


def probe_ras_endpoint(endpoint: str, timeout_seconds: float = 2.0) -> str:
    """Return "" when the RAS TCP port accepts connections, else a reason.

    This only proves that something listens on the port; it is used to tell an
    unreachable RAS apart from a credential problem in user-facing messages.
    """
    parsed = split_endpoint(endpoint)
    if parsed is None:
        return f"некорректный адрес RAS «{endpoint}»"
    try:
        with socket.create_connection(parsed, timeout=timeout_seconds):
            return ""
    except OSError as exc:
        return exc.strerror or exc.__class__.__name__


class RacClient:
    """The only layer allowed to execute rac.exe operations."""

    def __init__(self, executable: Path, timeout_seconds: float = 30) -> None:
        self.executable = executable
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _secrets(command: Sequence[str]) -> list[str]:
        secrets: list[str] = []
        for index, value in enumerate(command):
            if value in {"--cluster-pwd", "--infobase-pwd"} and index + 1 < len(command):
                secrets.append(command[index + 1])
            elif value.startswith(("--cluster-pwd=", "--infobase-pwd=")):
                secrets.append(value.split("=", 1)[1])
        return sorted({item for item in secrets if item}, key=len, reverse=True)

    @staticmethod
    def _scrub(text: str, secrets: Sequence[str]) -> str:
        for secret in secrets:
            text = text.replace(secret, "***")
        return text

    def _run(self, arguments: Sequence[str]) -> str:
        command = [str(self.executable), *arguments]
        secrets = self._secrets(command)
        log.debug("Выполняется команда RAC: %s", " ".join(self._redact(command)))
        try:
            completed = subprocess.run(
                command,
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.timeout_seconds,
                check=False,
                **_windows_process_options(),
            )
        except subprocess.TimeoutExpired:
            # str(TimeoutExpired) contains the whole command line including
            # --cluster-pwd; never propagate it.
            raise RacTimeoutError(
                f"rac.exe не ответил за {self.timeout_seconds:g} с; RAS недоступен или перегружен"
            ) from None
        except OSError as exc:
            reason = self._scrub(exc.strerror or str(exc), secrets)
            raise RacError(f"Не удалось запустить rac.exe ({self.executable}): {reason}") from None
        stdout = self._scrub(decode_windows_output(completed.stdout).strip(), secrets)
        stderr = self._scrub(decode_windows_output(completed.stderr).strip(), secrets)
        if completed.returncode != 0:
            message = stderr or stdout or f"rac.exe завершился с кодом {completed.returncode}"
            log.error("Ошибка rac.exe (код %s): %s", completed.returncode, message)
            raise classify_rac_message(message)(message)
        return stdout

    @staticmethod
    def _redact(command: Sequence[str]) -> list[str]:
        result = list(command)
        for index, value in enumerate(result):
            if value in {"--cluster-pwd", "--infobase-pwd"}:
                if index + 1 < len(result):
                    result[index + 1] = "***"
            elif value.startswith(("--cluster-pwd=", "--infobase-pwd=")):
                result[index] = value.split("=", 1)[0] + "=***"
        return result

    @staticmethod
    def _credentials(user: str, password: str) -> list[str]:
        args: list[str] = []
        if user:
            args.append(f"--cluster-user={user}")
        if password:
            args.append(f"--cluster-pwd={password}")
        return args

    _VERSION_COMPONENT = re.compile(r"^\d+(?:\.\d+){1,3}$")

    def version(self) -> str:
        # `--version` is supported by current RAC builds; a successful help call is
        # an acceptable presence check for builds that do not expose it. Neither
        # switch exists on many real-world rac.exe builds (they only accept
        # `host[:port] <command> ...`), so both commonly fail there with a
        # non-zero exit code; that must not surface as an unhandled error from a
        # purely informational "about" probe.
        try:
            return self._run(["--version"]).splitlines()[0]
        except RacError:
            pass
        try:
            output = self._run(["help"])
            if output:
                return output.splitlines()[0]
        except RacError:
            pass
        # Fall back to the version number embedded in the standard installation
        # path (".../1cv8/8.5.1.1343/bin/rac.exe"), which 1C:Enterprise always
        # uses and which reflects the platform build shipping this rac.exe.
        # Split on both separators (not Path(...).parts): the configured path is
        # always a Windows path, but this process may run on either OS, and a
        # bare PosixPath does not split on backslashes.
        for part in re.split(r"[\\/]+", str(self.executable)):
            if self._VERSION_COMPONENT.match(part):
                return part
        return "Не удалось определить"

    def list_clusters(self, endpoint: str) -> list[dict[str, str]]:
        return parse_records(self._run(["cluster", "list", endpoint]))

    def list_infobases(self, endpoint: str, cluster_id: str, user: str, password: str) -> list[dict[str, str]]:
        args = ["infobase", "summary", "list", f"--cluster={cluster_id}"]
        args += self._credentials(user, password) + [endpoint]
        return parse_records(self._run(args))

    def list_sessions(self, endpoint: str, cluster_id: str, user: str, password: str) -> list[dict[str, str]]:
        args = ["session", "list", f"--cluster={cluster_id}"]
        args += self._credentials(user, password) + [endpoint]
        return parse_records(self._run(args))

    def terminate_session(
        self,
        endpoint: str,
        cluster_id: str,
        session_id: str,
        user: str,
        password: str,
        error_message: str,
    ) -> None:
        """Terminate one session selected by the controller."""
        args = [
            "session",
            "terminate",
            f"--cluster={cluster_id}",
            *self._credentials(user, password),
            f"--session={session_id}",
            f"--error-message={error_message}",
            endpoint,
        ]
        self._run(args)
