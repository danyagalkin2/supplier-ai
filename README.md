# Supplier AI

Локальное рабочее пространство для анализа исторических коммерческих предложений. Доступны загрузка PDF, DOCX и EML напрямую или из ZIP и RAR, каталог, подбор пяти предложений, согласование характеристик, ручная проверка, оценка качества и контроль расходов. Для сжатых RAR на Windows используется UnRAR из WinRAR, на Linux Docker-образ включает unar. Для DOCX создаётся предпросмотр текста и таблиц, для EML — текста письма и вложений PDF/DOCX. Исходные файлы доступны для скачивания в карточке документа.

**Оценка поиска.** Кнопка «Запустить оценку» проверяет пять запросов по текущему каталогу. Строгий результат сверяется с эталоном Excel и поправками по исходным КП из `evaluation/datasets/catalog-correction.json`. Отдельный офлайн-бенчмарк использует 16 синтетических КП из `demo/benchmark_phones` и отдельную базу. Его можно пересобрать командой `python -m scripts.refresh_phone_benchmark`. Синтетический набор предназначен для проверки регрессий поиска.

## Рабочий запуск на Windows

Откройте [Supplier AI](http://127.0.0.1:8000). Приложение использует PostgreSQL 17 в отдельном экземпляре на `127.0.0.1:55437`. Данные PostgreSQL лежат в `data/runtime/postgres-local`. Строка подключения хранится в локальном `data/runtime/database.url`, который исключён из Git. Исходные файлы КП остаются в `data/raw` и `data/uploads`. SQLite-снимок перед переносом сохранён в `data/runtime/supplier-pre-postgres-*.sqlite3`.

Если PostgreSQL остановлен после перезагрузки, из корня проекта запустите его отдельным процессом. Если PostgreSQL уже работает, достаточно последней команды.

```powershell
Start-Process -FilePath 'D:\PGadmin\bin\postgres.exe' -ArgumentList '-D','data/runtime/postgres-local' -WorkingDirectory (Get-Location).Path -WindowStyle Hidden -RedirectStandardOutput 'data/runtime/postgres-local.stdout.log' -RedirectStandardError 'data/runtime/postgres-local.stderr.log'
.\.venv\Scripts\python.exe -X utf8 -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

Для входа используется `admin`. Если пароль ещё не меняли, он находится в локальном файле `data/runtime/first-login.txt`. Сменить пароль можно командой `python -m scripts.admin`, затем перезапустить приложение.

## Проверка с пустой базой

Из корня проекта выполните `.venv/bin/python -m scripts.manual_run` и откройте http://127.0.0.1:8766. Каждый запуск создаёт отдельную SQLite-базу и пустой каталог для PDF и OCR в `data/manual/session-…`. Вход — admin с текущим паролем. Первоначальный импорт и согласование схемы выполняет пользователь.

1. Проверьте нулевые счётчики документов и позиций на экране «Обзор».
2. Откройте «Документы» и загрузите тестовое КП. Извлечение использует Polza.ai: распознанный текст передаётся Gemini. Без ключа файл сохранится, а обработка завершится ошибкой, которую можно повторить после настройки.
3. Откройте позиции и оригинал документа. Сверьте название, цену единицы, валюту и страницу. В разделе «Категории и атрибуты» утвердите категорию для публикации. Для поиска по характеристике проверьте и утвердите её имя, тип и единицу.
4. В каталоге выберите утверждённую категорию. Для повтора с нуля остановите процесс через Ctrl+C и снова выполните команду. Путь каждой сессии печатается в терминале.

Счётчик расходов Polza.ai общий для всех сессий и хранится отдельно от каталога. Повтор AI-поиска после неподтверждённого ответа запускается отдельной кнопкой и учитывается в том же бюджете.

## Установка и запуск с нуля

Нужны Python 3.12, Node 22+ и Tesseract OCR с языковыми данными `rus` и `eng` (для сканов). На macOS можно установить `brew install tesseract tesseract-lang poppler`. Поместите выданные исходники в `input_data`. Создайте `.env` из `.env.example` только при первом запуске. Для обработки загружаемых документов нужен ключ Polza.ai: весь распознанный текст КП отправляется в Gemini, вызовы расходуют бюджет приложения. Без ключа документ сохраняется со статусом ошибки и доступен для повтора. Для автономной установки используется SQLite. Чтобы использовать PostgreSQL, укажите `SUPPLIER_DATABASE_URL` в формате SQLAlchemy `postgresql+psycopg` и создайте пустую БД с правами владельца.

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
uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

### Windows (PowerShell)

Установите Python 3.12 (с добавлением в `PATH` или через `py -3.12`) и Node.js 22+. При первом запуске с OCR `docling` скачает веса моделей в локальный кеш (`%USERPROFILE%\.cache`), для обработки загружаемых КП дополнительно нужны Tesseract с языками rus/eng, Poppler (pdftoppm в PATH для повторного чтения единиц) и доступ к Polza.ai.

```powershell
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
Push-Location frontend; npm ci; npm run build; Pop-Location
python -m scripts.admin --init
python -m scripts.manual_run
```

Для новой демонстрационной базы выполните `python -m scripts.prepare_data`, `python -m scripts.bootstrap demo` и запустите Uvicorn на порту 8000. При блокировке активации виртуального окружения запускайте команды напрямую через `.venv\Scripts\python.exe`.

Вариант Docker Compose запускается командой `docker compose up --build`. Задайте POSTGRES_PASSWORD из букв и цифр в .env. Перед запуском освободите порт 8765. Контейнер использует отдельную PostgreSQL и общий журнал расходов data/llm. Проверенный запуск на этой машине выполнен без контейнеров.

## Тесты и демонстрация

```sh
.venv/bin/python -m pytest -q
.venv/bin/python -m evaluation.benchmark
```

Браузерный тест `tests/e2e/smoke.cjs` использует установленный Playwright, адрес `APP_URL` и опциональный `CHROME_PATH`. Для приёмочного прогона Т1–Т6 используйте отдельное тестовое окружение и записывайте фактический результат, статус и найденные ошибки.

[Сценарий показа](demo/README.md) · [Архитектура](docs/ARCHITECTURE.md) · [Исходные материалы](docs/DATA_ANALYSIS.md) · [Методика оценки](docs/EVALUATION.md) · [Лимиты и пилот](docs/OPENROUTER.md) · [Ограничения](docs/LIMITATIONS.md)
