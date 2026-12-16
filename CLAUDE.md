# CLAUDE.md

## Про проєкт

Власна CRM для heatrecovery.shop: кожне замовлення належить одній із чотирьох юросіб (2 ТОВ і 2 ФОП), а фіскальний чек і ТТН Нової пошти йдуть з її каси Вчасно.Каса та її кабінету НП. Канали замовлень: сайт на ModX (miniShop2), Prom, Rozetka. Повне завдання та етапи — у `SPEC.md`.

## Стек

Python 3.12, Django 5.2, PostgreSQL 16, Celery + Redis (beat_schedule у `config/settings.py`), httpx, cryptography (Fernet), Django-шаблони + HTMX (вендорний `static/js/htmx.min.js`, без CDN) + Tailwind (standalone CLI, без Node), pytest + pytest-django + respx, ruff. Розгортання: Docker Compose (web, worker, beat, postgres, redis, caddy).

## Структура

- `config/` — налаштування (усе з змінних оточення через django-environ), Celery, URL.
- `apps/core` — користувачі, ролі, журнал змін, `/healthz`, вхід/вихід, `core.logging.RedactFilter`.
- `apps/entities` — юрособи, їхні каси й ключі НП, правила призначення.
- `apps/catalog` — товари, ціни, собівартість (імпорт YML).
- `apps/orders` — клієнти, замовлення, статуси, оплати.
- `apps/integrations/{novaposhta,vchasno_kasa,prom,rozetka,modx}` — інтеграції.
- `apps/reports` — звіти й контроль лімітів ФОП.
- `templates/`, `static/` — шаблони та статика; `static/css/app.css` збирається Tailwind-ом і не комітиться.

## Як запускати і тестувати

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # заповнити значення
make css                        # завантажує Tailwind CLI у bin/ і збирає static/css/app.css
python manage.py migrate
python manage.py runserver
```

Тести (потрібні PostgreSQL 16 і змінні оточення з `.env`, див. `.env.example`):

```bash
ruff check . && ruff format --check .
python manage.py makemigrations --check --dry-run
pytest --cov
```

Docker: `docker compose up --build`.

## Інтеграції: додаткові правила зі SPEC

- Кожен модуль `integrations/*` отримує юрособу (`LegalEntity`) і бере ключі лише з неї. Жоден модуль не читає ключі з глобальних налаштувань.
- Запити до НП і Вчасно.Каса йдуть тільки через чергу Celery: кнопка в інтерфейсі ставить задачу, результат пишеться в замовлення, помилка видна менеджеру.
- Перед кожною інтеграцією спершу прочитати офіційну документацію API (Нова пошта API 2.0, Вчасно.Каса, Prom, Rozetka Seller API) і записати в план методи, які буде використано. Вигадувати назви методів заборонено.

## Ролі та журнал змін

Ролі: `owner` (Власник), `manager` (Менеджер), `accountant` (Бухгалтер) — поле `User.role`, єдине джерело правди. `is_staff`/`is_superuser` виводяться з ролі автоматично (лише власник) і закріплені check-обмеженням у БД; адмінка відкрита тільки власникам.

**Доступи — лише через capabilities** (`apps/core/permissions.py`, одна таблиця `ROLE_CAPABILITIES`):

- Перевіряти право, а не роль: `request.user.has_capability(Capability.VIEW_COST)`, декоратор `@capability_required(Capability.VIEW_REPORTS)`, міксин `CapabilityRequiredMixin` з `required_capability = ...`, у шаблонах `{% load capabilities %}{% if user|has_capability:"view_cost" %}`.
- Собівартість/маржа — `view_cost`; ключі й токени (навіть замасковані) — `view_api_keys`; юрособи, каси, НП, правила — `manage_legal_entities`; звіти — `view_reports`; журнал — `view_audit_log`. Нове право — додати в `Capability` і в таблицю, і розширити тест-матрицю в `tests/test_permissions.py`.
- Невідома назва права кидає `UnknownCapabilityError` (fail closed). `is_superuser` не є обходом. Django Groups/permissions не використовуємо.
- Приховувати дані треба і в шаблоні, і у view/queryset/формі/експорті (не лише ховати колонку).

**Журнал змін — лише через `apps/core/audit.py`:**

- Модель, зміни якої треба журналювати, наслідує `AuditedModel`, оголошує allowlist `audit_fields = (...)` і `audit_sensitive_fields = frozenset({...})`, а менеджер будує з `AuditedQuerySet` (він забороняє `update()`/`bulk_update()` відстежуваних полів).
- Логуються тільки поля з `audit_fields`. Телефони й адреси клієнтів туди не додавати; якщо факт зміни потрібен — внести поле в `audit_sensitive_fields` (пишеться маркер «змінено» без значення). Токени, ключі, паролі — завжди в `audit_sensitive_fields` (поля з назвою на password/token/api_key/secret маскуються і без цього).
- Хто і чому — через `audit_context`: `with audit_context(user=request.user, source=AuditSource.MANUAL, reason=reason): order.save()`. Для правил `source=RULE, reason="Правило #<id>"`, для Celery/інтеграцій `INTEGRATION`, інакше `SYSTEM`. Без контексту зміна пишеться як «Система» без користувача.
- `AuditedModel.save()` читає старі значення з БД (`select_for_update`) і пише журнал у тій самій транзакції. Окрема подія — `record_change(obj, field, old, new, *, user, source, reason)` усередині `transaction.atomic()`; іншого способу писати в `AuditLog` немає.
- `AuditLog` тільки на додавання: заборонено в моделі, queryset, адмінці й тригером PostgreSQL (міграція `core.0002`). Не обходити.

## Правила для Claude Code

Ці правила йдуть у CLAUDE.md репозиторію і діють на кожному етапі.

- **Ключі.** Токени Вчасно.Каса і ключі НП ніколи не потрапляють у код, git, логи чи повідомлення про помилки. У базі тільки зашифровані; ключ шифрування лише в змінній оточення.
- **Гроші й фіскалізація.** Фіскальний чек і ТТН створюються тільки дією людини або правилом, яке Андрій увімкнув. Жоден тест не б'є в бойову касу.
- **Ідемпотентність.** Кожен запит, що створює чек чи ТТН, має ключ повтору; повторна задача не створює другий документ.
- **Тести.** Кожна інтеграція має тести на моках (respx) зі збереженими реальними відповідями API. Покриття модулів `entities`, `orders`, `integrations` — не менше 80%.
- **Помилки.** Невдалий запит до зовнішнього API позначає замовлення й показує менеджеру причину зрозумілими словами; задача повторюється до 3 разів з паузою.
- **Персональні дані.** Телефони й адреси клієнтів не пишуться в логи; доступ до бази тільки з сервера.
- **Звіт по етапу.** Короткий звіт: що зроблено, як перевірити руками, які тести додано, що лишилось.
