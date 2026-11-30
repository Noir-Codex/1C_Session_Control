# Agentic Development Workflow

## Команда агентов

1. Orchestrator — координация
2. Architect — архитектура
3. Control Center Agent
4. Server Node Agent
5. Client Agent Agent
6. Shared Protocol Agent
7. Frontend/UI Agent
8. QA/Testing Agent
9. Security/Release Agent

## Пример: "Добавить удалённое завершение сеанса"

### Architect
Определяет:
- кто инициирует;
- кто исполняет;
- offline policy.

### Shared Protocol
Добавляет:
- TERMINATE_SESSION command;
- payload schema;
- result schema.

### Control Center
Добавляет:
- кнопку/endpoint создания команды;
- command tracking.

### Server Node
Исполняет команду через локальный RAC.

### Client Agent
Исполняет команду локально для файлового сеанса, если target — Client Agent.

### UI
Добавляет действие и статусы.

### QA
Проверяет:
- правильный target;
- неправильный target;
- offline;
- success/failure;
- два узла одновременно.

### Security
Проверяет:
- authorization;
- audit log;
- command permissions.

## Пример: "Изменить дизайн Server Node"

Не нужны:
- Shared Protocol;
- Security;
- Client Agent.

Нужны:
- Orchestrator;
- Server Node Agent;
- Frontend/UI Agent;
- QA.

## Пример: "Добавить Astra Linux"

Нужны:
- Architect;
- Server Node;
- Client Agent;
- Shared Protocol при изменении capabilities;
- QA;
- Security/Release.

## Правило handoff

Каждый агент передаёт следующему:
- что изменено;
- файлы;
- новые контракты;
- ограничения;
- тесты;
- известные риски.

Нельзя считать задачу завершённой, пока QA не проверил интеграцию для крупного изменения.
