# AGENTS.md — Agentic Development Rules for 1C Session Control

## Назначение

Этот файл является главным правилом агентской разработки проекта **1C Session Control**.

Проект разрабатывается не одним универсальным агентом, а командой специализированных ролей.

Каждый агент отвечает только за свою область.

Главная цель — не допускать ситуаций, когда один агент одновременно меняет архитектуру, backend, протокол, UI, установщики и тесты без разделения ответственности.

---

# 1. Команда агентов

В проекте используются следующие роли:

## 00 — Orchestrator / Lead

Файл:

```text
agents/00_ORCHESTRATOR.md
```

Главный координатор.

Он:

- принимает сложную задачу;
- разбивает её на подзадачи;
- определяет затронутые компоненты;
- назначает профильных агентов;
- следит за архитектурными границами;
- собирает результаты;
- организует QA;
- проверяет интеграцию.

---

## 01 — Architect

Файл:

```text
agents/01_ARCHITECT.md
```

Отвечает за:

- архитектуру;
- границы приложений;
- data flow;
- ownership данных;
- автономность;
- offline behavior;
- масштабирование;
- Windows/Astra Linux;
- разделение core/platform.

---

## 02 — Control Center Agent

Файл:

```text
agents/02_CONTROL_CENTER.md
```

Отвечает только за:

```text
control-center/
```

и связанную с ним бизнес-логику центрального мониторинга.

---

## 03 — Server Node Agent

Файл:

```text
agents/03_SERVER_NODE.md
```

Отвечает только за:

```text
server-node/
```

и локальный контроль одного сервера 1С через RAS/RAC.

---

## 04 — Client Agent

Файл:

```text
agents/04_CLIENT_AGENT.md
```

Отвечает только за:

```text
client-agent/
```

и контроль файловых баз / локальных процессов 1С.

---

## 05 — Shared Protocol Agent

Файл:

```text
agents/05_SHARED_PROTOCOL.md
```

Отвечает за:

```text
shared/
```

и все общие сетевые контракты.

---

## 06 — Frontend / UI Agent

Файл:

```text
agents/06_FRONTEND_UI.md
```

Отвечает за:

- UI;
- UX;
- CSS;
- layout;
- компоненты;
- дизайн-систему;
- адаптивность;
- визуальную консистентность.

Не должен менять бизнес-логику без необходимости.

---

## 07 — QA / Testing Agent

Файл:

```text
agents/07_QA_TESTING.md
```

Независимо проверяет:

- функциональность;
- интеграцию;
- регрессии;
- offline/reconnect;
- UI;
- многосерверность;
- правильность маршрутизации команд.

---

## 08 — Security / Release Agent

Файл:

```text
agents/08_SECURITY_RELEASE.md
```

Отвечает за:

- authentication;
- registration tokens;
- TLS;
- secrets;
- Windows Service;
- установщики;
- packaging;
- release;
- upgrade;
- recovery.

---

# 2. Базовая архитектура проекта

Проект состоит из трёх самостоятельных приложений.

## Control Center

Центральный мониторинг и координация.

```text
Control Center
    = видит всю инфраструктуру
```

Он НЕ является Server Node.

Он НЕ должен подключаться к самому себе.

---

## Server Node

Полноценное приложение локального сервера 1С.

```text
Server Node
    = управляет одним локальным сервером 1С
```

Он должен работать даже без Control Center.

Подключение к Control Center — дополнительная функция.

---

## Client Agent

Локальный исполнитель файловых баз.

```text
Client Agent
    = контролирует локальный ПК / терминальный сервер
```

Service содержит критическую логику.

Tray — только UI.

---

# 3. Главное правило работы

Для любой задачи сначала определить её сложность.

## Простая локальная задача

Если изменение:

- касается только одного компонента;
- не меняет API;
- не меняет wire protocol;
- не меняет архитектуру;
- не затрагивает security;
- не требует изменения нескольких приложений;

можно сразу использовать профильного агента.

Пример:

```text
"Добавить колонку IP в таблицу Server Node"
```

Работают:

```text
Server Node Agent
Frontend/UI Agent
QA Agent
```

---

## Сложная или межкомпонентная задача

Если задача:

- затрагивает два и более приложения;
- меняет API;
- меняет протокол;
- меняет модель данных;
- меняет механизм лимитов;
- меняет регистрацию;
- меняет offline behavior;
- меняет security;
- меняет упаковку/службы;
- добавляет новый тип компонента;

обязательно начинать с:

```text
00_ORCHESTRATOR.md
```

Orchestrator определяет дальнейшую последовательность.

---

# 4. Когда Architect обязателен

Architect Agent должен участвовать, если меняется:

- ответственность компонента;
- направление соединения;
- ownership данных;
- модель команд;
- механизм лимитов;
- механизм резервирования;
- offline mode;
- масштабирование;
- платформа Windows/Linux;
- service architecture;
- способ взаимодействия Server Node и Control Center.

Нельзя принимать такие решения локально внутри одного компонента.

---

# 5. Когда Shared Protocol Agent обязателен

Если появляется или меняется:

- API request;
- API response;
- registration;
- heartbeat;
- snapshot;
- command;
- command result;
- capabilities;
- protocol version;
- enum, используемый несколькими приложениями;

обязательно привлечь:

```text
05_SHARED_PROTOCOL.md
```

Другие агенты не должны молча менять wire contract.

---

# 6. Когда UI Agent обязателен

Frontend/UI Agent должен участвовать, если задача меняет:

- экран;
- таблицу;
- форму;
- навигацию;
- sidebar;
- modal;
- layout;
- CSS;
- design system;
- responsive;
- login;
- tray UI.

UI Agent не должен менять backend только ради удобства верстки.

Если ему требуется новый data field или endpoint — запросить изменение у соответствующего backend-агента через Orchestrator.

---

# 7. QA обязателен для завершения крупных задач

Крупная задача не считается завершённой без QA-проверки.

QA должен получить:

- описание задачи;
- изменённые компоненты;
- новые контракты;
- ожидаемое поведение;
- известные ограничения.

QA проверяет не только happy path.

---

# 8. Security / Release обязателен, если меняется

- login;
- token;
- secret;
- registration;
- TLS;
- permissions;
- Windows Service;
- systemd;
- installer;
- executable packaging;
- update;
- storage credentials;
- firewall;
- network exposure.

---

# 9. Стандартный workflow сложной задачи

Использовать следующую последовательность:

```text
USER REQUEST
      ↓
ORCHESTRATOR
      ↓
ARCHITECT (если требуется)
      ↓
SHARED PROTOCOL (если меняется контракт)
      ↓
КОМПОНЕНТНЫЕ АГЕНТЫ
      ↓
FRONTEND/UI (если есть UI)
      ↓
SECURITY/RELEASE (если требуется)
      ↓
QA
      ↓
ORCHESTRATOR FINAL REVIEW
```

---

# 10. Параллельная работа

Допускается параллельная работа агентов, если контракт уже определён.

Пример:

После утверждения `CommandRequest` и `CommandResult` параллельно могут работать:

```text
Control Center Agent
Server Node Agent
Client Agent
Frontend/UI Agent
```

Но Shared Protocol должен быть согласован ДО начала несовместимых реализаций.

---

# 11. Handoff между агентами

Каждый агент перед передачей работы обязан сообщить:

## Что изменено

- компонент;
- файлы;
- функции.

## Контракт

- новые API;
- модели;
- поля;
- enums;
- команды.

## Ограничения

- что нельзя менять;
- известные edge cases.

## Проверки

- unit tests;
- integration tests;
- ручные проверки.

## Риски

- потенциальные проблемы;
- технический долг.

---

# 12. Ownership файлов

## Control Center Agent

Основной ownership:

```text
control-center/**
```

## Server Node Agent

```text
server-node/**
```

## Client Agent

```text
client-agent/**
```

## Shared Protocol Agent

```text
shared/**
```

## Frontend/UI Agent

UI-файлы всех компонентов, но только после согласования с владельцем компонента.

## QA Agent

```text
tests/**
```

и тестовые конфигурации.

## Security/Release Agent

```text
installer/**
packaging/**
release/**
service/**
```

и security-related configuration.

---

# 13. Изменения вне своей зоны

Агент не должен самостоятельно менять чужую подсистему, если проблема требует владельца этой подсистемы.

Пример:

Server Node Agent обнаружил, что Control Center не принимает новый статус.

Неправильно:

```text
Server Node Agent сам меняет Control Center API.
```

Правильно:

```text
Server Node Agent сообщает требуемое изменение
→ Orchestrator
→ Shared Protocol Agent
→ Control Center Agent
```

---

# 14. Архитектурные запреты

НЕЛЬЗЯ:

- превращать Server Node в простую форму подключения;
- делать Control Center клиентом Control Center;
- запускать одинаковую главную страницу для Control Center и Server Node;
- удалять локальный интерфейс Server Node;
- переносить локальный RAC executor в Control Center как основную модель;
- смешивать Client Agent и Server Node;
- делать Tray владельцем критической логики;
- делать узлы полностью зависимыми от доступности центра;
- смешивать три приложения в один монолит;
- ломать поддержку Astra Linux будущими Windows-only решениями в core.

---

# 15. Git-правила

Перед крупными правками:

```bash
git status
git diff
```

Без прямой команды пользователя нельзя выполнять:

```bash
git reset --hard
git clean -fd
git push --force
```

Не удалять пользовательские изменения.

Не переписывать историю Git без запроса.

---

# 16. Тестирование

Минимум после межкомпонентных изменений:

## Control Center

- registration;
- heartbeat;
- offline;
- commands;
- aggregation.

## Server Node

- local RAS;
- local RAC;
- local sessions;
- автономность;
- reconnect.

## Client Agent

- service;
- tray independence;
- local detection;
- offline;
- reconnect.

## Protocol

- serialization;
- validation;
- compatibility.

## UI

- 1366×768;
- 1920×1080;
- zoom 100%;
- zoom 125%;
- empty states;
- error states;
- long values.

---

# 17. Definition of Done

Задача считается завершённой только если:

1. Архитектурные роли не нарушены.
2. Все нужные агенты отработали.
3. Контракты согласованы.
4. Реализация завершена.
5. UI не сломан.
6. Автономность не сломана.
7. Security-проверка выполнена, если требуется.
8. QA завершён.
9. Результат интегрирован.
10. Orchestrator провёл финальную проверку.

---

# 18. Файлы агентов

Полный набор находится в:

```text
agents/
```

Список:

```text
agents/
├── 00_ORCHESTRATOR.md
├── 01_ARCHITECT.md
├── 02_CONTROL_CENTER.md
├── 03_SERVER_NODE.md
├── 04_CLIENT_AGENT.md
├── 05_SHARED_PROTOCOL.md
├── 06_FRONTEND_UI.md
├── 07_QA_TESTING.md
├── 08_SECURITY_RELEASE.md
└── TEAM_WORKFLOW.md
```

Перед работой профильный агент обязан прочитать свой файл.

Для сложной задачи сначала читать:

```text
agents/00_ORCHESTRATOR.md
```

---

# 19. Основной принцип агентской разработки

Не использовать подход:

```text
"Один агент делает всё".
```

Использовать:

```text
Orchestrator
    ↓
специализированные агенты
    ↓
контракты
    ↓
независимая реализация
    ↓
QA
    ↓
интеграция
```

Каждый агент отвечает за свою область.

Это обязательное правило проекта.


# Add to root AGENTS.md

## Team Lead delivery policy

For substantial tasks, the primary agent is Team Lead and must use $teamlead-quality-gate.

Specialists report to Team Lead, not directly to the user.

Required loop:

spec -> implementation -> review -> quality checks -> QA -> defects -> fixes -> re-test -> acceptance

If QA returns FAIL, Team Lead assigns the defects back to the responsible agent and repeats verification.

The task may return to the user only as:
- ACCEPTED, with evidence; or
- BLOCKED_EXTERNAL, when progress truly requires user-only input/approval or an unavailable external environment.

A failed test, ordinary bug, lint/type error, or unsuccessful implementation attempt is not an external blocker.

Use specialist agents for architecture, control_center, server_node, client_agent, shared protocol, UI, QA, and security/release.

When the Codex surface supports subagents/worktrees, use isolated worktrees for independent concurrent implementation. Never allow concurrent agents to edit the same files.

Final QA should be independent from the implementation author when multi-agent capability is available.

Never claim checks that were not actually run.


# ОБЯЗАТЕЛЬНОЕ ИСПОЛЬЗОВАНИЕ PROJECT SKILLS

В проекте уже существуют project skills в каталоге:

```text
.agents/skills/
```

Перед выполнением задачи Team Lead обязан проверить доступные skills в этой папке и использовать подходящие skills по назначению.

На данный момент в проекте доступны:

```text
onec-ras-rac
python-quality-gate
qa-acceptance-loop
release-readiness
session-control-ui
shared-protocol-contracts
teamlead-quality-gate
windows-service-python
```

Не придумывай несуществующие skills.

Не ссылайся на skill, которого нет в `.agents/skills/`.

Если для задачи нужен отсутствующий skill, сначала используй существующие инструкции проекта и только при реальной необходимости предложи создать новый skill.

## Основной Team Lead skill

Для любой крупной задачи обязательно использовать:

```text
$teamlead-quality-gate
```

Он управляет полным циклом:

```text
DISCOVERY
↓
PLAN
↓
IMPLEMENTATION
↓
REVIEW
↓
TEST
↓
QA
↓
FIX
↓
RETEST
↓
ACCEPTED
```

Team Lead не имеет права завершать задачу после первой реализации.

---

## RAS/RAC

Для разработки и исправления работы Server Node с 1С использовать:

```text
$onec-ras-rac
```

Использовать при работе с:

- ras.exe;
- rac.exe;
- кластерами 1С;
- информационными базами;
- серверными сеансами;
- завершением серверных сеансов;
- парсингом RAC;
- ошибками RAS/RAC;
- subprocess для RAC.

---

## Shared Protocol

Если меняется взаимодействие между:

```text
Control Center
Server Node
Client Agent
```

обязательно использовать:

```text
$shared-protocol-contracts
```

Это касается:

- registration;
- heartbeat;
- snapshots;
- commands;
- command results;
- capabilities;
- Pydantic models;
- API contracts;
- shared enums.

Сначала должен быть согласован контракт.

Только после этого можно параллельно изменять компоненты.

---

## Windows Service

Для:

```text
Server Node Service
Client Agent Service
Tray
автозапуск
Windows Service
IPC
background monitoring
service recovery
```

использовать:

```text
$windows-service-python
```

Критическая логика не должна зависеть от открытого GUI.

---

## UI

Для изменения интерфейсов:

```text
Control Center
Server Node
Client Agent Tray
```

использовать:

```text
$session-control-ui
```

Skill должен сохранять различие интерфейсов:

```text
Control Center
= общий мониторинг всей инфраструктуры

Server Node
= локальное управление одним сервером 1С
```

Нельзя снова делать их одинаковыми.

---

## Python Quality

После любых существенных изменений Python-кода использовать:

```text
$python-quality-gate
```

Он должен проверить доступные в проекте:

```text
pytest
lint
format check
type checking
integration tests
imports
syntax
```

Нельзя утверждать, что проверка прошла, если соответствующая команда реально не запускалась.

---

## QA

После реализации крупной задачи обязательно использовать:

```text
$qa-acceptance-loop
```

QA должен быть независимым от разработчика, если multi-agent механизм это позволяет.

QA возвращает только:

```text
PASS
FAIL
BLOCKED
```

Если:

```text
FAIL
```

Team Lead обязан вернуть дефекты соответствующим агентам.

После исправления снова:

```text
python-quality-gate
↓
qa-acceptance-loop
```

Цикл продолжается до:

```text
PASS
```

---

## Release

Когда задача затрагивает:

- установщики;
- Windows Service;
- production configuration;
- TLS;
- токены;
- secrets;
- packaging;
- обновления;
- сборку EXE;
- выпуск версии;

использовать:

```text
$release-readiness
```

---

# СВЯЗЬ AGENTS И SKILLS

Не путай Agents и Skills.

## Agents

Находятся:

```text
agents/
```

Agents отвечают за РОЛЬ исполнителя.

Например:

```text
agents/02_CONTROL_CENTER.md
= разработчик Control Center

agents/03_SERVER_NODE.md
= разработчик Server Node

agents/07_QA_TESTING.md
= тестировщик
```

## Skills

Находятся:

```text
.agents/skills/
```

Skills отвечают за СПОСОБ выполнения специализированной работы.

Например:

```text
Server Node Agent
+
$onec-ras-rac
```

или:

```text
QA Agent
+
$qa-acceptance-loop
```

или:

```text
Control Center Agent
+
$shared-protocol-contracts
```

---

# ПРИМЕР ПРАВИЛЬНОГО РАСПРЕДЕЛЕНИЯ

Задача:

```text
Добавить удалённое завершение сеанса из Control Center
```

Team Lead должен организовать работу следующим образом.

## 1. Architect

Прочитать:

```text
agents/01_ARCHITECT.md
```

Определить архитектуру команды.

## 2. Shared Protocol Agent

Прочитать:

```text
agents/05_SHARED_PROTOCOL.md
```

Использовать:

```text
$shared-protocol-contracts
```

Определить:

```text
TerminateSessionCommand
CommandResult
target_id
session_id
command_id
```

## 3. После готового контракта — параллельно

### Control Center Agent

Прочитать:

```text
agents/02_CONTROL_CENTER.md
```

Реализовать отправку команды.

### Server Node Agent

Прочитать:

```text
agents/03_SERVER_NODE.md
```

Использовать:

```text
$onec-ras-rac
```

Реализовать выполнение команды через локальный RAC.

### UI Agent

Прочитать:

```text
agents/06_FRONTEND_UI.md
```

Использовать:

```text
$session-control-ui
```

Добавить действие завершения сеанса.

Эти агенты могут работать одновременно после фиксации общего контракта, если не изменяют одни и те же файлы.

## 4. Team Lead

После получения изменений:

- проверить diff;
- проверить архитектуру;
- интегрировать изменения.

Использовать:

```text
$python-quality-gate
```

## 5. QA Agent

Прочитать:

```text
agents/07_QA_TESTING.md
```

Использовать:

```text
$qa-acceptance-loop
```

Проверить:

```text
Control Center
↓
SERVER-01
↓
нужный session terminated
```

и обязательно отрицательный сценарий:

```text
команда SERVER-01
не должна выполниться на SERVER-02
```

## 6. Если QA = FAIL

Team Lead НЕ возвращается к пользователю.

Он возвращает дефект соответствующему агенту.

После исправления:

```text
$python-quality-gate
↓
$qa-acceptance-loop
```

Повторять до:

```text
PASS
```

---

# ГЛАВНОЕ ПРАВИЛО

Используй существующих агентов из:

```text
agents/
```

и существующие skills из:

```text
.agents/skills/
```

Agents определяют:

```text
КТО делает работу
```

Skills определяют:

```text
КАК выполнять специализированную работу
```

Team Lead определяет:

```text
КОМУ
В КАКОМ ПОРЯДКЕ
И КОГДА ЗАДАЧА МОЖЕТ БЫТЬ ПРИНЯТА
```

Не завершай крупную задачу до прохождения:

```text
Team Lead Review
+
Python Quality Gate
+
QA Acceptance Loop
```

Финальное состояние:

```text
ACCEPTED
```

только после:

```text
QA = PASS
```
