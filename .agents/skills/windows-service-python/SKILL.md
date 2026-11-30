---
name: windows-service-python
description: Designs Python Windows Services and companion Tray/admin UI for Server Node or Client Agent, including lifecycle, recovery, paths, IPC, logging, and packaging boundaries. Use for Windows service/autostart/service-GUI separation work.
---

# Python Windows Service

Critical monitoring/control must not depend on an open GUI.

Use:
- Service for monitoring, control, communication, persistence.
- GUI/Tray as a client of that service.
- Explicit IPC/local API between them.

Closing Tray must not stop Client Agent service.

## Lifecycle

Support predictable install/start/stop/restart/shutdown/recovery.
Long-running loops need bounded waits and clean stop handling.

## Paths

Do not hard-code developer paths.
Use platform path abstraction.

Windows application data may use ProgramData for:
- config;
- cache/database;
- logs;
- certificates/identity.

Per-user GUI preferences may use the user profile/app-data location.

## Security

Use least required service privileges.
Protect tokens/credentials.
Do not expose admin IPC broadly.

## Packaging

End users must not need a separate Python installation.
Verify bundled dependencies and writable data/log paths.

## Tests

Cover:
- start/stop;
- restart/recovery;
- service without GUI;
- Tray exit;
- central outage/reconnect;
- config persistence.
