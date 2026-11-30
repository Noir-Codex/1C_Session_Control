from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Mapping

from shared.protocol import ComponentEvent


def _protect(value: str) -> str:
    if not value:
        return value
    if os.name == "nt":
        import win32crypt
        protected = win32crypt.CryptProtectData(
            value.encode("utf-8"), "1C Session Control Server Node", None, None, None, 0x4
        )
        encrypted = protected[1] if isinstance(protected, tuple) else protected
        return "dpapi:" + base64.b64encode(encrypted).decode("ascii")
    return "plain:" + base64.b64encode(value.encode("utf-8")).decode("ascii")


def _unprotect(value: str) -> str:
    if value.startswith("dpapi:"):
        import win32crypt
        unprotected = win32crypt.CryptUnprotectData(base64.b64decode(value[6:]), None, None, None, 0)
        raw = unprotected[1] if isinstance(unprotected, tuple) else unprotected
        return raw.decode("utf-8")
    if value.startswith("plain:"):
        return base64.b64decode(value[6:]).decode("utf-8")
    return value


def _atomic_write_text(path: Path, text: str) -> None:
    """Write via a temp file and replace; retry briefly on Windows sharing locks.

    On Windows ``os.replace`` fails with PermissionError while another thread
    (for example the UI reading status.json) holds the destination open.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    temporary.write_text(text, encoding="utf-8")
    try:
        for attempt in range(10):
            try:
                temporary.replace(path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


@dataclass
class NodeConfig:
    node_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    name: str = ""
    center_url: str = ""
    center_enabled: bool = True
    registration_token: str = ""
    node_token: str = ""
    verify_tls: bool = True
    heartbeat_interval: int = 10
    rac_path: str = ""
    ras_name: str = "Локальный сервер 1С"
    ras_host: str = "127.0.0.1"
    ras_port: int = 1545
    poll_interval_seconds: float = 2.0
    topology_refresh_seconds: float = 60.0
    cluster_user: str = ""
    cluster_password: str = ""
    local_setup_complete: bool = False

    @classmethod
    def load(cls, path: Path) -> "NodeConfig":
        if not path.is_file():
            return cls()
        values = json.loads(path.read_text(encoding="utf-8-sig"))
        known = {key: value for key, value in values.items() if key in cls.__dataclass_fields__}
        for key in ("registration_token", "node_token"):
            known[key] = _unprotect(str(known.get(key, "")))
        # Credentials are accepted only through the local administrator login.
        # Ignore values written by older releases without attempting to decrypt
        # them, so a moved config remains readable on Linux too.
        known["cluster_user"] = ""
        known["cluster_password"] = ""
        return cls(**known)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        values = asdict(self)
        # Drop the legacy fields entirely: RAC credentials must never survive
        # a process restart or be read by the outgoing node runtime.
        values.pop("cluster_user", None)
        values.pop("cluster_password", None)
        for key in ("registration_token", "node_token"):
            values[key] = _protect(str(values[key]))
        _atomic_write_text(path, json.dumps(values, ensure_ascii=False, indent=2))


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path: Path, value) -> None:
    _atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2))


class NodeEventOutbox:
    """Durable, bounded queue for idempotently reported Server Node events."""

    MAX_PENDING_EVENTS = 5_000
    MAX_ACTIVE_FINGERPRINTS = 20_000
    MAX_BATCH_SIZE = 100

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = RLock()
        self._events: list[dict[str, Any]] = []
        self._active: dict[str, list[str]] = {}
        self._load()

    @staticmethod
    def _normalize_event(event: Mapping[str, Any]) -> dict[str, Any]:
        values = dict(event)
        values.setdefault("event_id", str(uuid.uuid4()))
        values.setdefault("occurred_at", datetime.now(timezone.utc).isoformat())
        validated = ComponentEvent(**values)
        model_dump = getattr(validated, "model_dump", None)
        normalized = (
            model_dump(exclude_none=True)
            if callable(model_dump)
            else validated.dict(exclude_none=True)
        )
        normalized["event_type"] = validated.event_type.value
        normalized["level"] = validated.level.value
        normalized["occurred_at"] = validated.occurred_at.astimezone(timezone.utc).isoformat()
        return normalized

    @staticmethod
    def fingerprint(namespace: str, value: object) -> str:
        raw = f"{namespace}\0{value}".encode("utf-8", errors="replace")
        return hashlib.sha256(raw).hexdigest()

    def _load(self) -> None:
        raw = load_json(self.path, {})
        if not isinstance(raw, dict) or raw.get("version") != 1:
            return
        queued = raw.get("events", [])
        if isinstance(queued, list):
            for item in queued[-self.MAX_PENDING_EVENTS:]:
                if not isinstance(item, dict) or not isinstance(item.get("payload"), dict):
                    continue
                try:
                    payload = self._normalize_event(item["payload"])
                except Exception:
                    continue
                self._events.append({
                    "fingerprint": str(item.get("fingerprint", "")),
                    "payload": payload,
                })
        active = raw.get("active", {})
        if isinstance(active, dict):
            remaining = self.MAX_ACTIVE_FINGERPRINTS
            for namespace, values in active.items():
                if remaining <= 0:
                    break
                if not isinstance(namespace, str) or not isinstance(values, list):
                    continue
                selected = [str(value) for value in values[:remaining] if value]
                if selected:
                    self._active[namespace] = selected
                    remaining -= len(selected)

    def _save(self) -> None:
        save_json(self.path, {
            "version": 1,
            "events": self._events,
            "active": self._active,
        })

    def pending(self, limit: int = MAX_BATCH_SIZE) -> list[dict[str, Any]]:
        selected_limit = max(0, min(int(limit), self.MAX_BATCH_SIZE))
        with self._lock:
            return [copy.deepcopy(item["payload"]) for item in self._events[:selected_limit]]

    def active_fingerprints(self, namespace: str) -> set[str]:
        with self._lock:
            return set(self._active.get(namespace, []))

    def acknowledge(self, event_ids: set[str] | list[str] | tuple[str, ...]) -> None:
        accepted = {str(value) for value in event_ids if str(value)}
        if not accepted:
            return
        with self._lock:
            previous = self._events
            remaining = [
                item for item in previous
                if str(item["payload"].get("event_id", "")) not in accepted
            ]
            if len(remaining) != len(previous):
                self._events = remaining
                try:
                    self._save()
                except Exception:
                    self._events = previous
                    raise

    def append(self, event: Mapping[str, Any]) -> str | None:
        payload = self._normalize_event(event)
        with self._lock:
            if len(self._events) >= self.MAX_PENDING_EVENTS:
                return None
            self._events.append({"fingerprint": "", "payload": payload})
            try:
                self._save()
            except Exception:
                self._events.pop()
                raise
            return str(payload["event_id"])

    def update_active(
        self,
        namespace: str,
        events: Mapping[str, Mapping[str, Any]],
    ) -> None:
        """Queue each newly active condition once, and clear resolved conditions.

        The active fingerprints survive successful delivery and process restarts,
        so a condition that persists for many polling cycles does not flood the
        outbox. A full outbox leaves new conditions inactive so a later cycle can
        enqueue them after older events are delivered.
        """
        if not namespace:
            raise ValueError("event namespace must not be empty")
        with self._lock:
            previous_events = self._events
            previous_active = self._active
            self._events = list(previous_events)
            self._active = {key: list(values) for key, values in previous_active.items()}
            queue_size_before = len(self._events)
            old = set(self._active.get(namespace, []))
            current = {str(key): value for key, value in events.items() if str(key)}
            kept = old & set(current)
            occupied = sum(len(values) for key, values in self._active.items() if key != namespace)
            available_fingerprints = max(0, self.MAX_ACTIVE_FINGERPRINTS - occupied)
            next_active = set(kept)

            pending_by_fingerprint = {
                str(item.get("fingerprint", ""))
                for item in self._events if item.get("fingerprint")
            }
            for fingerprint in sorted(set(current) - old):
                if fingerprint in pending_by_fingerprint:
                    next_active.add(fingerprint)
                    continue
                if len(next_active) >= available_fingerprints:
                    break
                if len(self._events) >= self.MAX_PENDING_EVENTS:
                    break
                try:
                    payload = self._normalize_event(current[fingerprint])
                except Exception:
                    self._events = previous_events
                    self._active = previous_active
                    raise
                self._events.append({"fingerprint": fingerprint, "payload": payload})
                pending_by_fingerprint.add(fingerprint)
                next_active.add(fingerprint)

            changed = next_active != old
            if next_active:
                self._active[namespace] = sorted(next_active)
            else:
                self._active.pop(namespace, None)
            if changed or len(self._events) != queue_size_before:
                try:
                    self._save()
                except Exception:
                    self._events = previous_events
                    self._active = previous_active
                    raise
