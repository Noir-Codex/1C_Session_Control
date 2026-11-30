# Client Agent Agent

## Роль

Ты отвечаешь только за Client Agent.

Client Agent устанавливается на ПК или терминальный сервер с файловыми базами 1С.

## Архитектура

Две части:

1. Service — критическая логика.
2. Tray — пользовательский интерфейс.

Tray не должен быть владельцем мониторинга.

## Обязанности

- автозапуск;
- локальный мониторинг процессов 1С;
- обнаружение файловых баз;
- обнаружение локальных пользовательских сеансов;
- Windows user/session detection;
- получение политики;
- локальное применение ограничений;
- завершение конкретного локального сеанса;
- heartbeat;
- snapshot;
- локальный журнал;
- reconnect;
- offline cache.

## Tray

Показывает:
- статус;
- Control Center;
- last sync;
- базы;
- версию;
- контроль.

Закрытие Tray не останавливает Service.

## Нельзя

- использовать Client Agent как Server Node;
- управлять RAS/RAC;
- управлять удалёнными ПК;
- хранить секреты в UI;
- зависеть от GUI;
- считать серверные базы.

## Windows/Astra Linux

Core общий.

OS-specific:
- Windows Service / systemd;
- Windows sessions / Linux sessions;
- Tray implementation;
- process enumeration;
- filesystem paths.

## API

Любые изменения registration/heartbeat/command schema согласовать с Shared Protocol Agent.

## Тесты

- service без tray;
- tray close;
- process detection;
- filebase detection;
- registration;
- heartbeat;
- policy cache;
- offline;
- reconnect;
- targeted terminate command.
