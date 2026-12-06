# Supplier AI

Локальное рабочее пространство для анализа исторических коммерческих предложений. На семи экранах доступны загрузка PDF и ZIP, каталог, подбор пяти предложений, согласование характеристик, ручная проверка, оценка качества и контроль расходов.

**Телефонный benchmark.** В исходном архиве 73 КП бытовая техника, а эталон Excel — смартфоны. Для проверки вкладки создан отдельный набор из 16 синтетических, правдоподобно оформленных КП, восстановленных по моделям и ценам Excel. Они проверяют функциональность поиска, но не являются исходными документами поставщиков и не дают независимого сравнения с историческими командами.

## Проверка с пустой базой

Из корня проекта выполните `.venv/bin/python -m scripts.manual_run` и откройте http://127.0.0.1:8766. Каждый запуск создаёт отдельную SQLite-базу и пустой каталог для PDF и OCR в `data/manual/session-…`. Вход — admin с текущим паролем. Первоначальный импорт и согласование схемы выполняет пользователь.

1. Проверьте нулевые счётчики документов и позиций на экране «Обзор».
2. Откройте «Документы» и загрузите один PDF или исходный ZIP из input_data. Для проверки на незнакомом материале загрузите собственное КП. По умолчанию обработка выполняется локально.
3. Откройте позиции и оригинал документа. Сверьте название, цену единицы, валюту и страницу. В разделе «Категории и атрибуты» утвердите категорию для публикации. Для поиска по характеристике проверьте и утвердите её имя, тип и единицу.
4. В каталоге выберите утверждённую категорию. Для повтора с нуля остановите процесс через Ctrl+C и снова выполните команду. Путь каждой сессии печатается в терминале.

Экран оценки читает отдельную базу `data/benchmark_phones.sqlite3` и архив `demo/benchmark_phones/Смартфоны-для-загрузки.zip`; обычная загрузка через «Документы» этот benchmark не меняет. Пересобрать набор, базу и отчёт можно одной командой: `.venv/bin/python -m scripts.refresh_phone_benchmark`. После обновления кода перезапустите сервер и обновите вкладку качества. Счётчик расходов OpenRouter общий для всех сессий.

## Открыть подготовленное демо

Перейдите на http://127.0.0.1:8765. Пользователь — `admin`. Первый случайный пароль находится в `data/runtime/first-login.txt` с правами 0600. Сменить его можно командой `.venv/bin/python -m scripts.admin`. Затем перезапустите сервер. Для текущей установки используется изолированный PostgreSQL 17 на локальном Unix-сокете.

## Установка и запуск с нуля

Нужны Python 3.12, Node 22+ и Tesseract OCR с языковыми данными `rus` и `eng` (для сканов). На macOS можно установить `brew install tesseract tesseract-lang poppler`. Поместите выданные исходники в `input_data`. Создайте `.env` из `.env.example` только при первом запуске. Для обработки загружаемых документов нужен ключ OpenRouter: весь распознанный текст КП отправляется в Gemini, вызовы расходуют бюджет приложения. Без ключа документ сохраняется со статусом ошибки и доступен для повтора. Для автономной установки используется SQLite. Чтобы использовать PostgreSQL, укажите `SUPPLIER_DATABASE_URL` в формате SQLAlchemy `postgresql+psycopg` и создайте пустую БД с правами владельца.

### macOS / Linux

```sh
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
(cd frontend && npm ci && npm run build)
python -m scripts.prepare_data
python -m scripts.admin --init
python -m scripts.bootstrap demo
.venv/bin/python -m scripts.refresh_phone_benchmark
uvicorn backend.app.main:app --host 127.0.0.1 --port 8765
```

### Windows (PowerShell)

Установите Python 3.12 (с добавлением в `PATH` или через `py -3.12`) и Node.js 22+. При первом запуске с OCR `docling` скачает веса моделей в локальный кеш (`%USERPROFILE%\.cache`), для обработки загружаемых КП дополнительно нужны Tesseract с языками rus/eng, Poppler (pdftoppm в PATH для повторного чтения единиц) и доступ к OpenRouter.

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
Push-Location frontend; npm ci; npm run build; Pop-Location
python -m scripts.admin --init
python -m scripts.manual_run
```

Для запуска демонстрационной базы на Windows выполните `python -m scripts.prepare_data`, `python -m scripts.bootstrap demo` и `python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8765`. Если PowerShell блокирует активацию `.venv\Scripts\Activate.ps1`, выполните `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` или запускайте команды напрямую через `.venv\Scripts\python.exe`.

Для повторного запуска достаточно последней команды. При перезагрузке Mac закрытый PostgreSQL можно поднять командой `/opt/homebrew/opt/postgresql@17/bin/pg_ctl -D data/runtime/postgres -l data/runtime/postgres.log -o "-k /private/tmp/supplier-ai-pg-27 -p 55437 -c listen_addresses=''" start`. Предварительно создайте каталог сокета с правами 0700, если система очистила /private/tmp.

Вариант Docker Compose запускается командой `docker compose up --build`. Задайте POSTGRES_PASSWORD из букв и цифр в .env. Перед запуском освободите порт 8765. Контейнер использует отдельную PostgreSQL и общий журнал расходов data/llm. Проверенный запуск на этой машине выполнен без контейнеров.

## Тесты и демонстрация

```sh
.venv/bin/python -m pytest -q
.venv/bin/python -m evaluation.benchmark
.venv/bin/python -m scripts.restore_demo
```

Восстановление демо создаёт новую SQLite-копию набора из 69 исходных КП и переключает локальный конфиг при следующем старте. Предыдущая БД и журнал расходов сохраняются. Телефонный benchmark остаётся отдельным. Браузерный тест tests/e2e/smoke.cjs использует установленный Playwright, адрес APP_URL и опциональный CHROME_PATH.

[Сценарий показа](demo/README.md) · [Архитектура](docs/ARCHITECTURE.md) · [Исходные материалы](docs/DATA_ANALYSIS.md) · [Методика оценки](docs/EVALUATION.md) · [Лимиты и пилот](docs/OPENROUTER.md) · [Ограничения](docs/LIMITATIONS.md)
