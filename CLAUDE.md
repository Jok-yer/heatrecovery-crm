# CLAUDE.md

## Про проєкт

Власна CRM для heatrecovery.shop: кожне замовлення належить одній із чотирьох юросіб (2 ТОВ і 2 ФОП), а фіскальний чек і ТТН Нової пошти йдуть з її каси Вчасно.Каса та її кабінету НП. Канали замовлень: сайт на ModX (miniShop2), Prom, Rozetka. Повне завдання та етапи — у `SPEC.md`.

## Стек

Python 3.12, Django 5.2, PostgreSQL 16, Celery + Redis (beat_schedule у `config/settings.py`), httpx, cryptography (Fernet), Django-шаблони + HTMX (вендорний `static/js/htmx.min.js`, без CDN) + Tailwind (standalone CLI, без Node), pytest + pytest-django + respx, ruff. Розгортання: Docker Compose (web, worker, beat, postgres, redis, caddy).

## Структура

- `config/` — налаштування (усе з змінних оточення через django-environ), Celery, URL.
- `apps/core` — користувачі, ролі, журнал змін, `/healthz`, вхід/вихід, `core.logging.RedactFilter`.
- `apps/entities` — юрособи, їхні каси й ключі НП (екрани `/settings/entities/`), правила призначення.
- `apps/catalog` — категорії, бренди, товари, собівартість; імпорт YML-фіду (`feed.py` — парсер, `importer.py` — завантаження й upsert, `costs.py` — імпорт собівартості з .xlsx/.csv), налаштування фіду (`CatalogSettings`), історія імпортів (`ImportRun`).
- `apps/orders` — клієнти (`Customer`, `phones.py`, `services.get_or_create_by_phone`); замовлення, статуси, оплати — Етап 3.
- `apps/integrations/{novaposhta,vchasno_kasa,prom,rozetka,modx}` — інтеграції; спільні `errors.py`, `http.py`; методи API — `docs/integrations.md`.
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

## Зашифровані поля й клієнти інтеграцій

- Секрети, які CRM надсилає в API (токени, API-ключі), — лише `apps.core.fields.EncryptedTextField`. У колонці тільки шифротекст Fernet; ключі — `FIELD_ENCRYPTION_KEY` (список через кому: перший шифрує, усі розшифровують). Ротація: новий ключ першим → `python manage.py rotate_field_keys` → прибрати старий. Невалідний ключ — застосунок не стартує.
- Секрет write-only: у формі — окреме не-модельне поле `PasswordInput(render_value=False)` (див. `apps/entities/forms.py::SecretAccountForm`), без initial; показуємо лише «збережено» і час оновлення. Порожнє поле = залишити, очищення — явним прапорцем. В адмінці секретні поля `exclude`. `__str__`/`__repr__` моделей секретів не містять.
- Секретні поля завжди в `audit_sensitive_fields`; моделі з секретами мають `for_user()` у queryset, що вимагає `manage_legal_entities` **і** `view_api_keys`.
- Клієнт інтеграції (`apps/integrations/<name>/client.py`) створюється лише `from_legal_entity()`/`from_account()`; має білий список дозволених методів/задач (НП — `ALLOWED_METHODS`, Каса — `ALLOWED_TASKS`, зараз лише task 18). Новий метод — спершу офіційна документація, потім рядок у `docs/integrations.md`, потім білий список.
- HTTP — через `apps/integrations/http.py` (тайм-аути, до 3 повторів лише для мережевих помилок і 5xx). Помилки — `IntegrationError` з українським `message` без секретів (тексти API — через `scrub()`), `raise ... from None`. Не логувати тіла й заголовки запитів.
- Виклик API — лише в Celery-задачі; аргумент задачі — `pk` акаунта, не ключ. Результат перевірки — у полях `last_check_*` акаунта; UI опитує його через HTMX.
- Тести інтеграцій — `respx` з payload-ами в `tests/fixtures/` (див. README там); реальних запитів до НП і Вчасно.Каса в тестах немає.

## Каталог: імпорт фіду й собівартості

- **Ключ upsert — `Product.external_id`** (id оферу у фіді). `sku` (`article`/`vendorCode`) **не унікальний** (у реальному фіді артикули повторюються): не використовувати його як ключ, збіг кількох товарів за артикулом — «неоднозначно», рядок пропускається й потрапляє до звіту.
- **Парсер (`feed.py`)** — потоковий `defusedxml.iterparse` з забороненими сутностями й зовнішніми посиланнями; `<!DOCTYPE yml_catalog SYSTEM "shops.dtd">` дозволений (DTD не завантажується). Невідомі теги йдуть у `raw["extra"]`, `param` — у `raw["params"]`, описи — у `raw["description*"]` (HTML: показувати лише як текст через `Product.description_text`, ніколи не рендерити як HTML). Реальний фід: товари мають `article` (не `vendorCode`), `price_old`, `price_promo` (поле `promo_price`, логіка поки не застосовується), категорії плоскі з одинарними лапками й `rz_id`.
- **Завантаження** — тільки `apps.integrations.http.download_to_file` (ті самі повтори, ліміт 200 МБ, загальний дедлайн). **Посилання на фід — секрет** (містить ключ): `CatalogSettings.feed_url` — `EncryptedTextField`, write-only форма, у `audit_sensitive_fields`; у логах, `ImportRun`, повідомленнях і аргументах задач — лише хост (`host_of`). Аргумент задачі — `pk` користувача.
- **Імпорт — лише в Celery-задачі** `catalog.import_feed` (кнопка «Оновити каталог» + HTMX-опитування; beat раз на добу вночі, нічого не робить без `auto_import_enabled`). Консольна команда `import_feed [--file шлях.xml] [--no-deactivate]` викликає ту саму `run_feed_import`.
- **Безпека даних:** спершу файл читається повністю (перевірка XML), і лише потім — запис у БД; пакетні upsert-и по 500 у транзакціях. Один імпорт одночасно — рядок `ImportRun(status=running)` із частковим унікальним індексом (мертвий запуск без активності 15 хв закривається). Товари яких немає у фіді → `active=False` (не видаляти) лише за повного успіху й якщо у фіді не менше 50% поточних активних; інакше — попередження без вимкнення.
- **Журнал:** тільки `cost` і `active` (`Product.audit_fields`). Ціни й решта з фіду не журналюються: товари створюються `bulk_create`, оновлення — `bulk_update` лише по `Product.FEED_FIELDS` (`cost`/`active` там немає). Вимкнення/повернення товару — `save(update_fields=["active"])` в `audit_context(source=INTEGRATION)`. Собівартість — лише через `save()` у `audit_context(source=MANUAL, user=...)`.
- **Собівартість приховується від менеджера** у view/queryset/шаблоні: `Product.objects.for_user(user)` відкладає поля `cost*`, параметри сортування за собівартістю/маржею без `view_cost` ігноруються. Нові списки/експорти товарів — тільки через `for_user`. Права: `manage_catalog` (власник), `import_cost` (власник, бухгалтер; правка потребує ще й `view_cost`), `manage_customers` (власник, менеджер).
- **Клієнти:** телефон — лише нормалізований E.164 (`apps.orders.phones.normalize_phone`), унікальний; дедуплікація — `get_or_create_by_phone` (порожні ім'я/email доповнює, наявні не перезаписує). `Customer` свідомо не `AuditedModel`; телефони не логуємо, не додаємо в `__str__`/`__repr__`.

## Правила для Claude Code

Ці правила йдуть у CLAUDE.md репозиторію і діють на кожному етапі.

- **Ключі.** Токени Вчасно.Каса і ключі НП ніколи не потрапляють у код, git, логи чи повідомлення про помилки. У базі тільки зашифровані; ключ шифрування лише в змінній оточення.
- **Гроші й фіскалізація.** Фіскальний чек і ТТН створюються тільки дією людини або правилом, яке Андрій увімкнув. Жоден тест не б'є в бойову касу.
- **Ідемпотентність.** Кожен запит, що створює чек чи ТТН, має ключ повтору; повторна задача не створює другий документ.
- **Тести.** Кожна інтеграція має тести на моках (respx) зі збереженими реальними відповідями API. Покриття модулів `entities`, `orders`, `integrations` — не менше 80%.
- **Помилки.** Невдалий запит до зовнішнього API позначає замовлення й показує менеджеру причину зрозумілими словами; задача повторюється до 3 разів з паузою.
- **Персональні дані.** Телефони й адреси клієнтів не пишуться в логи; доступ до бази тільки з сервера.
- **Звіт по етапу.** Короткий звіт: що зроблено, як перевірити руками, які тести додано, що лишилось.
