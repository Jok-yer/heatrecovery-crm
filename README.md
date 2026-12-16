# Heatrecovery CRM

Власна CRM для heatrecovery.shop: замовлення з сайту (ModX), Prom і Rozetka, призначення юрособи, ТТН Нової пошти та чеки Вчасно.Каса. Завдання й етапи — у [SPEC.md](SPEC.md), правила роботи — у [CLAUDE.md](CLAUDE.md).

Поточний стан: **Етап 0 (каркас)** — вхід, ролі (власник / менеджер / бухгалтер), журнал змін (`/audit/`), головна сторінка-заглушка, `/healthz`, Celery, Docker.

## Швидкий старт (Docker Compose)

```bash
cp .env.example .env
# Заповніть .env: SECRET_KEY, FIELD_ENCRYPTION_KEY, POSTGRES_PASSWORD (і той самий пароль у DATABASE_URL).
docker compose up --build -d
docker compose ps          # усі сервіси мають бути healthy
```

Підказки для генерації ключів є в `.env.example`.

CRM відкривається на `https://localhost` (Caddy видає внутрішній самопідписаний сертифікат, браузер попередить про ненадійність — це нормально для локального запуску). Публічний HTTPS із справжнім доменом (Let's Encrypt) буде налаштовано пізніше: достатньо вказати домен у `SITE_ADDRESS`.

Postgres і Redis назовні не публікуються — вони доступні лише всередині мережі Docker Compose. Дані лежать в іменованих томах (`postgres_data`, `redis_data`, `caddy_data`, `caddy_config`).

Міграції виконуються автоматично при старті контейнера `web`.

## Перший користувач (власник)

<!-- OWNER_COMMAND -->
Перший власник створюється командою `create_owner`. Пароль ніколи не передається аргументом командного рядка (інакше він потрапить в історію shell і в `ps`) і ніде не друкується.

Інтерактивно (пароль вводиться приховано, двічі):

```bash
docker compose exec web python manage.py create_owner --username andrii --email andriy@example.com
```

Зі скрипта — пароль з першого рядка stdin:

```bash
printf '%s\n' "$OWNER_PASSWORD" | docker compose exec -T web \
  python manage.py create_owner --username andrii --password-stdin
```

Пароль перевіряється валідаторами Django (мінімум 12 символів, не надто простий, не схожий на логін). Створення власника записується в журнал змін (джерело «Система»).

Далі власник заходить в адмінку (`/admin/`) і заводить менеджерів та бухгалтерів, обираючи роль. Адмінка доступна лише власникам; журнал змін — на сторінці `/audit/` (теж лише власник). Користувачів не видаляють, а деактивують: журнал і далі на них посилається. Останнього активного власника не можна деактивувати чи понизити.

## Локальна розробка і тести

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
make css                  # збірка Tailwind (standalone-бінарник завантажується у bin/, не комітиться)
```

Для тестів потрібні PostgreSQL 16 і Redis (Redis для самих тестів не обов'язковий, але `REDIS_URL` має бути заданий). Приклад:

```bash
export SECRET_KEY=test DEBUG=False ALLOWED_HOSTS=testserver,localhost \
  DATABASE_URL=postgres://crm:crm@127.0.0.1:5432/crm REDIS_URL=redis://127.0.0.1:6379/0 \
  FIELD_ENCRYPTION_KEY=test SECURE_COOKIES=False
ruff check . && ruff format --check .
pytest --cov
```

CI (`.github/workflows/ci.yml`) запускає те саме на кожен push і PR.
