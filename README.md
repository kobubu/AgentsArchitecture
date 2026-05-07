# Agents Architecture (reference implementation)

Репозиторий реализует практическую заготовку архитектуры ИИ-агента на основе двух статей:

- `Part 1`: `AgentTurn`, `AgentPlanItem`, `AgentEvent`
- `Part 2`: `ApprovalGrant`, `SessionContext`, `ProjectContext`, `BackgroundJob`, `WorkerHeartbeat`, `EventCursor`

Идея: все длинно-живущие данные хранятся в durable state, а не в памяти процесса.

## Что уже реализовано

- SQLAlchemy модели для всех ключевых persistent сущностей:
  - `agent_turns`
  - `agent_plan_items`
  - `agent_events`
  - `approval_grants`
  - `session_contexts`
  - `project_contexts`
  - `background_jobs`
  - `worker_heartbeats`
  - `event_cursors`
- Политика санитизации payload (`payload_policy`) для безопасного сохранения событий/джобов
- Сервисный слой:
  - `TurnService` (создание turn, планов, событий, выходов/ошибок)
  - `ApprovalService` (валидация и выдача approval-грантов)
  - `ProjectService` (базовая блокировка проекта по активной операции)
  - `BackgroundJobService` (очередь, lease, retry, завершение/ошибка)
  - `Worker` (рабочий цикл исполнения джобов с retry-переобработкой)
- Минимальный FastAPI:
  - создание сессии, turn, плана, чтение событий по cursor
  - выдача approval и создание фонавого job

## Быстрый старт

1. Установить зависимости:

```bash
pip install -e .
```

2. Запустить API:

```bash
uvicorn agents_architecture.api:app --reload --port 8000
```

3. Создать session:

```bash
curl -X POST http://127.0.0.1:8000/sessions \
  -H "Content-Type: application/json" \
  -d "{\"session_id\":\"session-1\"}"
```

4. Переиспользовать endpointы по вашему workflow.

## Примечание

Это скелет для архитектуры, а не production-ready система:
- не реализован полный LLM loop
- нет полного аудита доступа и миграций БД
- нет очереди с `SELECT ... FOR UPDATE SKIP LOCKED` для SQLite, но логика claim-lease уже заложена и готова для Postgres
