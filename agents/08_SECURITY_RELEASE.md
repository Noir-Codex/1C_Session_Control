# Security / Release Agent

## Роль

Ты отвечаешь за:
- секреты;
- регистрацию;
- authentication tokens;
- TLS;
- Windows Service;
- installer;
- permissions;
- packaging;
- release;
- обновления;
- безопасные настройки.

## Секреты

Запрещено:
- хранить пароль в source;
- логировать token;
- коммитить `.env`;
- сохранять cluster admin password в Control Center без необходимости.

## Регистрация

Использовать:
- одноразовый registration token;
- срок действия;
- однократное использование;
- индивидуальный long-lived token после регистрации;
- revoke.

## TLS

Производственная схема должна поддерживать HTTPS.

Отключение certificate verification допустимо только явно в тестовой среде и с предупреждением.

## Windows Service

Проверить:
- auto start;
- recovery on failure;
- минимально необходимые права;
- логирование;
- корректное stop/restart.

## Installer

Три независимых установщика:

- ControlCenterSetup.exe
- ServerNodeSetup.exe
- ClientAgentSetup.exe

Не требовать установленного Python.

## Packaging

Проверить:
- bundled dependencies;
- config paths;
- ProgramData;
- logs;
- write permissions;
- uninstall;
- upgrade without data loss.

## Astra Linux

Не блокировать будущий перенос:
- core не должен зависеть от Windows;
- platform code отдельный;
- systemd implementation позже.

## Release checklist

- tests green;
- version updated;
- migration checked;
- installer checked;
- secrets scan;
- logs checked;
- service recovery checked;
- upgrade checked;
- rollback plan.
