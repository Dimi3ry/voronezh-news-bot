# Бот новостей Воронежа для Telegram-канала

Автоматический Telegram-бот на Python, который собирает новости о Воронеже из проверенных официальных RSS-лент воронежских СМИ, отсеивает нерелевантные материалы и дубли между разными изданиями и публикует посты (с фотографиями и хэштегами, по умолчанию без указания источника — при необходимости включается через `INCLUDE_SOURCE=true`) в ваш Telegram-канал.

## Возможности

- **7 проверенных воронежских источников** в `sources.json` (РИА «Воронеж», МОЁ! Online, Вести Воронеж, Горком36, TV Губерния, Абирег, Коммуна) с возможностью легко добавлять или отключать ленты.
- **Умная гео-фильтрация (`VORONEZH_SCOPE`)**:
  - `city` *(по умолчанию)* — преимущественно новости города Воронежа (городские события, транспорт, улицы, «Факел», «Буран», вузы, мэрия).
  - `region` — новости Воронежа и Воронежской области (районы, трассы, областные новости), при этом отбрасываются федеральные статьи и новости других регионов.
  - `all` — публиковать всё из включённых источников (с учётом `INCLUDE_KEYWORDS` / `EXCLUDE_KEYWORDS`).
- **Двухуровневая дедупликация в SQLite**:
  - точная по каноническому URL (без UTM-меток) и `GUID`;
  - смысловая (нечёткая) по заголовкам — если одну и ту же новость написали сразу несколько изданий, в канал уйдёт только первая.
- **Защита от флуда при первом запуске**: публикует не больше `INITIAL_POST_LIMIT` (по умолчанию 3) самых свежих новостей, а остальные текущие записи помечает как уже прочитанные.
- **Работа с изображениями**: скачивает фото из RSS (включая `WEBP` и кириллические URL), конвертирует при необходимости в `JPEG` через Pillow, а при ошибке автоматически отправляет текстовый пост с предпросмотром ссылки.
- **Управление из Telegram (опционально)**: если указать свой ID в `TELEGRAM_ADMIN_IDS`, бот принимает в личных сообщениях команды `/status`, `/fetch`, `/sources`, `/pause`, `/resume`, `/help`.

---

## Быстрый старт

### 1. Создайте бота и настройте канал

1. Откройте в Telegram [@BotFather](https://t.me/BotFather), отправьте `/newbot`, задайте имя и username бота и скопируйте **токен**.
2. Создайте Telegram-канал (или откройте существующий) и **добавьте бота в администраторы канала** с правом **Публикация сообщений (Post Messages)**.
3. Узнайте идентификатор канала:
   - для публичного канала используйте `@username_kanala`;
   - для приватного канала перешлите любой пост из него боту вроде `@getmyid_bot` — ID будет вида `-1001234567890`.
4. *(Опционально)* Узнайте свой личный Telegram ID через `@userinfobot`, чтобы управлять ботом командами в личке.

### 2. Установите зависимости и заполните `.env`

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .
copy .env.example .env
```

Откройте `.env` и заполните как минимум:

```env
TELEGRAM_BOT_TOKEN=ваш_токен_от_BotFather
TELEGRAM_CHANNEL_ID=@ваш_канал
```

### 3. Проверьте работу перед боевым запуском

Проверка всех RSS-лент:

```powershell
python -m voronezh_news_bot --check-sources
```

Тестовый прогон без отправки в Telegram и без записи в базу (`dry-run`):

```powershell
python -m voronezh_news_bot --dry-run
```

Проверка подключения к боту и каналу:

```powershell
python -m voronezh_news_bot --check-telegram
```

Если хотите начать канал «с чистого листа» и публиковать только новости, которые появятся **после** запуска, выполните первичную индексацию без постинга:

```powershell
python -m voronezh_news_bot --seed
```

### 4. Запустите бота

Постоянная работа (опрос лент каждые `POLL_INTERVAL_SECONDS` секунд + приём админ-команд):

```powershell
python -m voronezh_news_bot
```

Разовый запуск (удобно для Windows Task Scheduler или `cron`):

```powershell
python -m voronezh_news_bot --once
```

---

## Запуск прямо на GitHub (без своего сервера)

В репозитории уже настроены два workflow в `.github/workflows/`:
- **CI** (`.github/workflows/ci.yml`) — автоматически запускает `flake8` и тесты на каждый `push` в `main`.
- **Run Voronezh News Bot** (`.github/workflows/run-bot.yml`) — запускает бота (`--once`) на серверах GitHub Actions вручную (`workflow_dispatch`) или по внешнему расписанию (`repository_dispatch` с `event_type: run-bot`, например через `cron-job.org`) и сохраняет базу просмотренных новостей `news_bot.db` в отдельную служебную ветку `bot-state` (ветка `main` остаётся чистой).

Чтобы бот заработал прямо из GitHub:

1. В репозитории откройте **Settings → Secrets and variables → Actions → Secrets** и добавьте **Repository secrets**:
   - `TELEGRAM_BOT_TOKEN` — токен от `@BotFather`
   - `TELEGRAM_CHANNEL_ID` — `@username` канала или `-100...`
   - *(опционально)* `TELEGRAM_ADMIN_IDS` — ваш user ID
2. *(Опционально)* Во вкладке **Variables** можно задать `VORONEZH_SCOPE` (`city` / `region` / `all`), `INITIAL_POST_LIMIT`, `SEND_IMAGES` и др.
3. Убедитесь, что в **Settings → Actions → General → Workflow permissions** выбрано **Read and write permissions** (нужно, чтобы бот сохранял `news_bot.db` в ветку `bot-state`).
4. Перейдите во вкладку **Actions → Run Voronezh News Bot → Run workflow**:
   - сначала можно выбрать режим `dry-run` для проверки;
   - затем `once` (опубликует до `INITIAL_POST_LIMIT` свежих новостей) или `seed` (отметит текущие новости прочитанными без постинга).
   - Для регулярного автоматического запуска без задержек настройте внешний планировщик (например, `cron-job.org`) на отправку `POST` в `repository_dispatch` (`{"event_type": "run-bot"}`).

---

## Запуск в Docker

```bash
cp .env.example .env
# заполните TELEGRAM_BOT_TOKEN и TELEGRAM_CHANNEL_ID в .env
docker compose up -d --build
```

Логи:

```bash
docker compose logs -f
```

---

## Настройка источников (`sources.json`)

Список лент хранится в [sources.json](sources.json). Можно отключить ненужный источник (`"enabled": false`) или добавить новый RSS/Atom-фид.

## Тесты

```powershell
python -m unittest discover -s tests -v
```
