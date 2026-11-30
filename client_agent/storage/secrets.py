from __future__ import annotations

import base64
import os


def protect(value: str) -> str:
    if not value or value.startswith(("dpapi:", "plain:")):
        return value
    if os.name == "nt":
        try:
            import win32crypt
        except ImportError as exc:
            raise RuntimeError("Для защиты ключа агента требуется pywin32") from exc
        protected = win32crypt.CryptProtectData(
            value.encode("utf-8"), "1C Session Control Agent", None, None, None, 0x4
        )
        encrypted = protected[1] if isinstance(protected, tuple) else protected
        return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
    return "plain:" + base64.b64encode(value.encode("utf-8")).decode("ascii")


def unprotect(value: str) -> str:
    if not value:
        return ""
    if value.startswith("dpapi:"):
        try:
            import win32crypt
        except ImportError as exc:
            raise RuntimeError("Для чтения защищённого ключа агента требуется pywin32") from exc
        encrypted = base64.b64decode(value[6:])
        unprotected = win32crypt.CryptUnprotectData(encrypted, None, None, None, 0)
        raw = unprotected[1] if isinstance(unprotected, tuple) else unprotected
        return raw.decode("utf-8")
    if value.startswith("plain:"):
        return base64.b64decode(value[6:]).decode("utf-8")
    return value

