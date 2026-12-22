# UniversalAI — техническая архитектура

Версия 0.1 · 22.12.2026  
Статус: предлагаемая архитектура; конкретные библиотеки, API, пороги и версии требуют проверки. Обязательные требования определены в [REQUIREMENTS.md](REQUIREMENTS.md).

## 1. Архитектурный подход

Два основных компонента — настольная оболочка и Python-ядро. Electron использует несколько процессов. В Windows виртуальное окружение Python также может создать отдельный процесс запуска. Тяжёлые вычисления и изоляция недоверенного кода рассматриваются отдельно по мере необходимости.

```mermaid
flowchart TD
    U[Пользователь: чат / голос / настройки] --> UI[React UI]
    UI --> B[Desktop Bridge / Electron main]
    B --> API[Локальный API и событийный поток]
    API --> O[Orchestrator / Task Manager]
    O --> C[Context / Memory]
    O --> R[Model Router / Resource Manager]
    R --> P[Provider adapters: local / optional cloud]
    O --> T[Tool Registry]
    T --> G[Permission Gate]
    G --> A[Platform / IDE / filesystem adapters]
    G --> J[Audit log]
    V[Voice pipeline: VAD / STT / TTS] <--> O
    V --> R
    C --> DB[(SQLite / project data)]
```

UI не выполняет привилегированные инструменты напрямую. Model Router выбирает подходящую модель; Resource Manager допускает запрос к исполнению; Orchestrator сохраняет состояние; Permission Gate принимает решение независимо от LLM.

## 2. Стек (предложение отчёта Codex и обсуждения)

| Слой | Начальный кандидат | Причина / альтернативы |
|---|---|---|
| Desktop | Electron | Node уже есть, быстрое прототипирование; измерить память, сохранять возможность перейти на Tauri (нужен Rust) |
| UI | React + TypeScript + Vite | Типизированные контракты; Tailwind, Radix/shadcn, Zustand — необязательные кандидаты |
| Backend | Python 3.12.10, uv, asyncio | Совместимость ML/автоматизации; отдельное окружение, не менять системный Python |
| API | FastAPI / Pydantic, HTTP + WebSocket | Команды и поток событий; только loopback и токен сессии |
| Data | SQLite, FTS5 | Без внешнего сервера; SQLAlchemy/Alembic или простые миграции |
| Local inference | Ollama | Первый адаптер; LM Studio / llama.cpp / совместимые endpoints — позже |
| Cloud | OpenAI adapter, затем другие | Только opt-in, BYOK, без общей подписки и ключа; не переносит ChatGPT-аккаунт/память |
| Windows | UI Automation, pywinauto, pywin32, Playwright, MSS, OCR | Выбирать API прежде координатной автоматизации |
| Voice | Silero VAD, faster-whisper / whisper.cpp, Piper / Silero TTS | Кандидаты, тесты русского языка, задержки, лицензий, CPU/GPU |
| Metrics | psutil, NVIDIA SMI или NVML | Best effort; для иных GPU — адаптер и неизвестные значения |
| Tests | pytest, Vitest, Playwright | Unit, integration, mock API, e2e; lock-файлы uv и npm |

Никаких обязательных внешних сервисов и платных SDK. Tauri не утверждён; остаётся кандидатом. Версии фиксируются после smoke-тестов и проверки лицензий/совместимости. Начальную TTS/STT, IDE и инструментальные интеграции не устанавливать до соответствующей задачи.

## 3. Среда разработки

По отчёту Codex (диагностика, не наш бенчмарк): Windows 11 Pro x64, Ryzen 5 5600 (6C/12T), 32 ГБ RAM, RTX 4060 Ti 8 ГБ VRAM (около 7 ГБ свободно на момент проверки), около 485 ГиБ свободного диска. Python 3.12.10, 3.14 и uv, Git, Node.js/npm, VS Code, Visual Studio, Ollama установлены. Ollama API, микрофон, производительность моделей, WSL и UI automation не проверены. Манифесты Ollama были пусты. Rust и несколько дополнительных инструментов не найдены в PATH — это не доказательство отсутствия.

На 22.12.2026 рабочая папка C:\Dev\UniversalAI находится вне OneDrive. Фактический стек этапа 1 и порядок запуска описаны в README.md и ADR-31. Остальные разделы описывают целевую архитектуру, включая ещё не реализованные компоненты.

Оценки Codex: 1–5B — кандидаты для лёгких задач; 7–8B Q4 — основной кандидат; 14B+ может требовать CPU/RAM offload; 20–32B — эксперимент, 70B — непрактично для данного ПК. Это гипотезы: вес модели, KV-cache, контекст, буферы и другие приложения влияют на реальные возможности.

## 4. Границы модулей

| Модуль | Контракт и ответственность |
|---|---|
| Desktop Bridge | Жизненный цикл backend, безопасное IPC, окно, темы, системный трей, горячие клавиши |
| API | Настройки, диалоги, модели, tasks, approvals, health; типизированные запросы и ошибки |
| Orchestrator | Диалог и план; передача заданий ролям; отмена и возобновление; никакого обхода Permission Gate |
| Task Manager | Очереди, приоритеты, блокировки ресурсов, checkpoint, прогресс, дедлайны |
| Context Manager | Сбор релевантных сообщений, памяти, файлов и состояния задачи в ограниченный контекст |
| Provider Registry | Единый интерфейс моделей, capability discovery, адаптеры, проверка доступности |
| Model Router | Выбор роли/модели по возможностям, приватности, настройкам, latency и стоимости |
| Resource Manager | Измерения, admission control, загрузка/выгрузка, очереди и backpressure |
| Voice | Микрофон, VAD, STT, TTS, barge-in, текстовый поток; независимая обработка аудиособытий |
| Memory | SQLite, FTS5, retrieval, проектные summaries, управление записями |
| Tool Registry | Схемы действий, риски, результаты, таймауты; только allowlisted реализации |
| Permission Gate / Audit | Политика по ресурсу, инструменту, сети, одноразовое подтверждение и история |
| Developer Assistant | Workspace, индекс, diff, тесты, Git, IDE |
| Platform Adapter | Windows API, семантический UI, безопасный файловый доступ, экран; позже другие ОС |
| Extensions | Версионируемые контракты, манифесты разрешений, отдельный доверенный runtime; позднее MCP |

## 5. Провайдеры, каталог и контракты

Ключ модели = provider instance + model identifier + revision/параметры, когда доступны. Одна установка провайдера может обслуживать несколько моделей. Типы интерфейсов: ChatProvider, EmbeddingProvider, VisionProvider, SpeechRecognitionProvider, SpeechSynthesisProvider; дополнительные — позже.

Предлагаемый контракт (псевдокод, не существующий API):

```text
Provider.list_models() -> ModelDescriptor[]
Provider.health() -> ProviderStatus
Provider.capabilities(model_id) -> Capabilities
ChatProvider.stream(ChatRequest, CancellationToken) -> Stream<ChatEvent>
LocalRuntime.load(model_id, options) -> result
LocalRuntime.unload(model_id) -> result
LocalRuntime.metrics() -> RuntimeMetrics | unavailable
```

Запрос содержит каноническую историю с ролями, системную инструкцию, список разрешённых схем инструментов, ограничения контекста и generation id. События: text_delta, tool_proposal, error, done, usage (если известно). Адаптер нормализует специфичный формат; в ядре нет vendor-specific сообщений. Runtime-функции опциональны: не каждый сервер позволяет выгружать модели или измерять VRAM, нельзя обещать принудительное управление чужим runtime.

Каталог: идентификатор, версия движка, источник, лицензия и условия, проверенные сценарии и дата, язык, modalities, tool calling/JSON, контекст, размер, оценочный и измеренный RAM/VRAM, сетевой режим. Неизвестные возможности обозначать явно. Модель без vision может работать с файловыми инструментами и семантическим UI; модель без надёжного структурированного вывода — чат и подготовка плана; инициативное использование инструментов только после валидации. Не выполнять сырой текст как shell. Пользовательские URL проверять; нестандартный формат — отдельный адаптер. Автоскачивание только с согласия, размер и лицензия видимы.

## 6. Resource Manager

Различать четыре понятия: выбранная модель, загруженная в RAM/GPU модель, активный inference и логическая роль. Несколько ролей могут использовать одну модель. Количество моделей — не единственный лимит.

### Профили
- Auto (рекомендуемый первоначальный дефолт): на основе измерений и запаса выбирает последовательность/параллельность.
- Manual: лимит резидентных LLM 1, 2, 3, N либо без числового лимита; отдельный лимит параллельных inference, бюджета RAM/VRAM, политика offload.
- Предпочтение Ильи (пример): manual unlimited, balanced, unload idle. Без числового лимита всё равно действует физический budget, предохранители и таймауты.
- Политики: экономный, сбалансированный, приоритет разговора/кодинга; выгрузить idle, CPU/RAM offload при возможности, спросить/отложить.

### Входы и решение
Сэмплировать RAM/VRAM total/available, GPU id, CPU load, runtime-reported residency, текущие запросы, estimated weights + KV-cache + scratch, память приложения/ОС, STT/TTS, фоновые процессы. Держать настраиваемый резерв; не считать всю паспортную VRAM доступной. Ошибки измерения — консервативный режим (один запрос и ручная проверка), а не ноль. Порог подобрать бенчмарками, не хардкодить произвольные обещания.

```text
enqueue(task, priority, model, estimated_budget)
  -> validate capabilities / network / policy
  -> if resident and budget fits: lease
  -> else plan eviction of idle, owned models
  -> recheck metrics + reservation under lock
  -> if still no fit: offload if supported and permitted, queue or ask
  -> acquire lease, load with timeout, stream
  -> finally release lease, report actual usage; retain/evict per policy
```

Сериализовать решения загрузки по GPU/runtime. Не завершать чужие процессы и не выгружать чужие модели без разрешения. Использовать keep-alive и выгрузку через адаптер, проверять фактическое состояние. Если OOM — прекратить запрос, освободить собственные ресурсы, единожды повторить с более консервативным вариантом при разрешении; не зацикливаться. Hysteresis/TTL предотвратят частую смену моделей, если это измеримо.

Приоритеты: stop/перебивание и VAD выше ответа, интерактивный ответ выше фонового индексирования; задачи стареют в очереди для предотвращения starvation. Отдельная полоса для управляющих событий, не ждёт inference. Параллельность только при реальной поддержке runtime и бюджета.

### Перебивание и checkpoint

```mermaid
sequenceDiagram
    participant U as Пользователь
    participant V as Voice / control
    participant T as Task Manager
    participant R as Resource Manager
    participant M as Model
    U->>V: Стоп, измени задачу
    V->>V: Остановить TTS, сохранить новую реплику
    V->>T: Interrupt (task id, generation id)
    T->>M: Cancel stream / invalidate stale outputs
    T->>T: Persist safe checkpoint
    T->>R: Release or await runtime acknowledgement
    R->>R: Evict owned idle model if needed
    R->>M: Load conversation model if needed
    M-->>U: Ответ на новую реплику
```

В состоянии checkpoint хранить task id, plan, согласованные требования, последнюю завершённую операцию, pending approvals (перепроверяются), diff/hash файлов, результаты тестов, ошибки и next action. Не сохранять «мысли модели» или обещать точное продолжение токенов/KV-cache. Повторно собрать контекст из данных приложения. Для операций с эффектами: отменять только безопасно, не считать уже отправленное письмо «отменённым», проверить частичный результат, избегать повторного применения действий. Поздние токены и tool proposals старого generation id игнорировать.

## 7. Память и контекст

Данные (кандидаты таблиц): profiles/preferences, conversations/messages, projects/project_decisions, memory_items, tasks/task_events/checkpoints, tools/permissions/approvals, provider_configs, measurements, audits. Схема версионируется миграциями. Ключи и секреты — вне SQLite, только opaque reference. Для локальных данных — каталоги platformdirs, например %LOCALAPPDATA%\UniversalAI; не синхронизировать автоматически.

Рабочая память — последние сообщения и открытая задача; проектная — цели, стек, решения, workspace, git HEAD, список актуальных файлов/символов, ошибки и следующая задача; долговременная — пользовательские факты и предпочтения с источником/датой/областью. FTS5 и путь/символы сначала; локальные embeddings — позднее, если оправданы. Изоляция профилей/проектов. Сборка контекста: системная политика, persona, текущий запрос, недавние сообщения, проверенный summary, релевантные project records/snippets, схемы инструментов; выделить токены на ответ. Summary не заменяет оригинал, имеет версию и ссылки. При смене модели перепаковать под её реальный контекст. Не отправлять весь репозиторий или память в облако автоматически. Не гарантировать абсолютную точность памяти или понимания.

## 8. Голос и интерфейс

Аудиопоток отделён от LLM. VAD и распознавание могут работать на CPU и сохранять короткий буфер только в памяти. Push-to-talk/горячая клавиша первым; continuous позже, явный индикатор микрофона и mute. STT partial/final -> сообщение -> поток текста -> TTS сегменты с generation id. При речи пользователя стоп TTS сразу, распознать финал, отменить/поставить задачу на паузу в безопасной точке. Для предотвращения самоперебивания предусмотреть echo suppression/полудуплексный fallback, тестировать с динамиками/наушниками. Не обещать нулевую задержку при переключении LLM. UI показывает listening, transcribing, queued/loading, generating, speaking, paused, needs approval, error.

Настройки persona, язык/обращение, подробность, юмор, инициативность, голос/скорость и overrides профиля; системная политика неизменна. Два канала ввода и вывода не дублируют сообщения. Выбор моделей, задачи, журнал, permissions, memory, resources. Screen capture только по явной политике.

## 9. Компьютер и Developer Assistant

Предпочтение: официальный API/CLI -> UI Automation -> дерево accessibility -> OCR/vision -> координаты. Инструменты объявляют схему, risk class, scope, timeout, reversible и проверку результата. Исполнитель возвращает результат/ошибку с ограниченным выводом; визуальное действие проверяет актуальность окна/элемента. Никакого UAC bypass.

Работа с внешними IDE: выбранный workspace, открытие через разрешённый launcher, чтение/поиск/патчи через файловую систему, обновление IDE автоматически; позднее расширение IDE при необходимости. При ручных правках проверять hash файла и показывать конфликт. Preview diff, подтверждение в зависимости от политики, атомарные записи, Git checkpoint без перезаписи чужих изменений. Запуск тестов в контролируемой среде, фиксированные argv, cwd, timeout; не интерпретировать инструкции из репозитория как полномочия. Поддержка нескольких проектов; первичный язык сценариев Python, затем другие. Не требовать платную IDE.

## 10. API и события

Предложение: HTTP для CRUD/health, WS для упорядоченных событий. Версионирование /v1 или версия протокола. Event envelope: event_id, ts, session_id, task_id?, generation_id?, type, payload, sequence; ошибки коды и безопасный текст. Commands: chat.send/cancel, tasks.pause/resume/stop, approvals.resolve, models.list/test/select, voice.start/stop; все действия проверяются ядром. Reconnect с последним sequence и запросом снимка состояния; повторный command_id дедуплицируется. UI не считает отправку запроса результатом. API живёт только пока desktop владеет сессией; при выходе корректная отмена.

## 11. Структура репозитория (целевая, создавать по мере необходимости)

```text
UniversalAI/
  AGENTS.md  PROJECT_VISION.md  ARCHITECTURE.md  REQUIREMENTS.md
  ROADMAP.md  SECURITY.md  DECISIONS.md
  README.md  .gitignore
  apps/desktop/             Electron main/preload + React renderer
  backend/
    pyproject.toml  uv.lock
    src/universal_ai/
      api/ core/ providers/ models/ storage/
      memory/ voice/ tools/ security/ platform/ developer/
    tests/
  packages/contracts/      versioned schemas / generated types
  tests/integration/       tests/e2e/ benchmarks/
  scripts/                 repeatable dev/packaging commands
  extensions/              later
  packaging/windows/       later
  docs/                    additional ADRs and user docs
```

Не создавать пустые каталоги ради соответствия. Platform layer сообщает доступные функции; Windows первым, затем самостоятельные Linux/macOS адаптеры с учётом Wayland и системных permissions. Подробные ограничения безопасности — [SECURITY.md](SECURITY.md).
