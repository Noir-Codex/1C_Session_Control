from __future__ import annotations

import os
import tempfile
from pathlib import Path


SYNC_MARKER_NAME = "sync.request"


def sync_marker_path(data_dir: Path) -> Path:
    return data_dir / "ipc" / SYNC_MARKER_NAME


def request_service_sync(data_dir: Path) -> None:
    """Signal the installed service using a data-free marker, never a second runtime.

    The installer grants interactive users write access only to the `ipc` directory.
    The service consumes the marker and performs a rate-limited normal heartbeat.
    No command payload is accepted from this directory.
    """
    directory = sync_marker_path(data_dir).parent
    directory.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix="sync-", suffix=".tmp", dir=directory)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as marker:
            marker.write("requested\n")
            marker.flush()
            os.fsync(marker.fileno())
        os.replace(temporary, sync_marker_path(data_dir))
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def consume_service_sync(data_dir: Path) -> bool:
    marker = sync_marker_path(data_dir)
    try:
        marker.unlink()
    except FileNotFoundError:
        return False
    except OSError:
        return False
    return True
