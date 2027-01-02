# Unified Coin Wallet — Монополия

Единый кошелёк виртуальных монет для Web и Telegram WebApp.

## 1. Архитектура

- `wallet.py` — независимый серверный модуль: `CoinWalletService` (пользователи, идентичности, кошельки, журнал, привязка, пакеты, заказы, транзакции, возвраты). Все изменения баланса только через него, под одним `threading.RLock`; списание не допускает отрицательного баланса.
- `server.py` — адаптер `ServerWalletStore` к CAS-документам Supabase `mono_kv` (`wallet:*`) или локальным `wallet_*.json`; API `/api/wallet*`, `/tg/webhook`; маршрутизация всех начислений/списаний профиля (матчи, задания, кейсы) через `CoinWalletService`.
- `index.html` — единый компонент кошелька (`#walletModal`) с адаптацией способа оплаты: Telegram Stars (`XTR`) или Web (только sandbox до одобрения провайдера).
- `bot.py` — команды `/terms`, `/paysupport`, установка Telegram webhook при наличии `TELEGRAM_WEBHOOK_URL`.

**Изоляция от партии:** монеты живут вне игрового движка. Покупка монет не меняет `balance`, поле, кубики, аренду, недвижимость и банкротства. Существующий профильный счётчик `coins` (кейсы) перенесён в кошелёк и остаётся его зеркалом.

## 2. Миграция базы данных

База — Supabase PostgREST, таблица `mono_kv(id text, data jsonb)`. Новые сущности хранятся отдельными документами с CAS-обёрткой `{"_rev": N, "payload": {...}}` (совместимо с существующими документами `profiles`, `avatars`, `matches`, `room:*`):

| Сущность | Документ `mono_kv` | Ключ записи |
|---|---|---|
| users | `wallet:users` | `user_id` |
| user_identities | `wallet:identities` | `provider:provider_user_id` |
| coin_wallets | `wallet:wallets` | `user_id` |
| coin_ledger | `wallet:ledger` | `operation_id` |
| coin_packages | `wallet:packages` | `package_id` |

Подтверждённые цены (в `wallet.py` → `APPROVED_PACKAGES`, серверный источник истины; при необходимости переопределяются env `COIN_PACKAGES_CONFIG`):

| Монет | Web, ₽ | Telegram Stars, ⭐ |
|---:|---:|---:|
| 1 000 | 49 | 25 |
| 5 000 | 199 | 100 |
| 10 000 | 349 | 175 |
| 25 000 | 799 | 400 |
| 50 000 | 1 449 | 725 |
| 100 000 | 2 699 | 1 350 |
| link_codes | `wallet:link_codes` | `link_id` |
| payment_orders | `wallet:orders` | `order_id` |
| payment_transactions | `wallet:transactions` | `transaction_id` (уникальный `provider_transaction_id`) |
| payment_refunds | `wallet:refunds` | `refund_id` |
| migrated | `wallet:migrated` | старый ключ профиля |

При первом запуске `seed_packages()` создаёт 6 пакетов (`1000, 5000, 10000, 25000, 50000, 100000`) с ценами **только из конфигурации сервера**; по умолчанию `is_active=false`. `_wallet_migrate_profiles()` однократно переносит существующие `profiles[k].coins` в кошельки без потери баланса.

## 3. Реализованные API

| Метод | Назначение |
|---|---|
| `POST /api/auth/session` | Выдаёт сессию + `user_id` + `wallet_balance`; Telegram `initData` проверяется HMAC `WebAppData` / `auth_date` |
| `POST /api/wallet` | Баланс, `user_id`, журнал, заказы, активные пакеты |
| `POST /api/wallet/link_code` | Одноразовый 6-значный код привязки (10 мин) |
| `POST /api/wallet/link` | Погашение кода другой сессией, объединение кошельков и идентичностей |
| `POST /api/wallet/orders` | Создание заказа (`telegram_stars` или `web_sandbox`), цена/mонеты с сервера |
| `POST /api/wallet/stars/invoice` | Создаёт заказ и вызывает Bot API `createInvoice` (XTR), возвращает `invoice_link` |
| `POST /tg/webhook` | `pre_checkout_query` (ответ <10 c), `successful_payment` (идемпотентно по `telegram_payment_charge_id`), `/terms`, `/paysupport` |
| `POST /api/wallet/webhook` | Web-провайдер: проверка `X-Wallet-Signature` HMAC-SHA256, суммы/валюты, идемпотентное начисление, отмена/возврат |
| `POST /api/wallet/pay/sandbox` | Только при `WALLET_SANDBOX=1`: тестовое подтверждение без реальных денег |
| `POST /api/wallet/refund` | Админский возврат (`X-Wallet-Admin`), при Stars вызывает `refundStarPayment`; при потраченных монетах не уводит в минус, ставит `manual_review` |

Статусы заказа: `pending`, `processing`, `paid`, `failed`, `cancelled`, `refunded`, `partially_refunded`.

## 4. Настройка платёжных провайдеров

Обязательные env на Render (`render.yaml`):
- `TELEGRAM_BOT_TOKEN` — подпись initData + Bot API.
- `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` — хранилище.
- `TELEGRAM_WEBHOOK_SECRET` — токен для `X-Telegram-Bot-Api-Secret-Token`.
- `TELEGRAM_WEBHOOK_URL=https://monopoly-webapp-7mm6.onrender.com/tg/webhook` — если включён webhook-режим (рекомендуется на Render). Затем `python bot.py` вызовет `setWebhook` с `allowed_updates=["message","pre_checkout_query"]`.
- `COIN_PACKAGES_CONFIG` (необязательно) — переопределение подтверждённых цен из `APPROVED_PACKAGES`, например:
  `{"1000":{"web_price":49,"web_currency":"RUB","telegram_stars_price":25,"is_active":true}}`.
  Без env автоматически применяются утверждённые цены из таблицы выше.
- `WALLET_WEBHOOK_SECRET` — секрет подписи webhook Web-провайдера.
- `WALLET_ADMIN_TOKEN` — токен админских возвратов (`X-Wallet-Admin`).
- `WALLET_SANDBOX=1` — включает тестовый Web-режим (реальные деньги не списываются).
- `YOOKASSA_SHOP_ID`, `YOOKASSA_SECRET_KEY` — магазин и секретный ключ ЮKassa (тестовый или боевой); при наличии Web-кнопки становятся «Оплатить».
- `YOOKASSA_RETURN_URL` (по умолчанию `https://monopoly-webapp-7mm6.onrender.com/?wallet_return=1`) — возврат после оплаты.
- `YOOKASSA_ENFORCE_IP=1` — дополнительно проверять IP уведомлений по списку ЮKassa.

**Web-провайдер: ЮKassa.** Адаптер реализован в `server.py`:
- `POST /api/wallet/orders` с `provider: "web_yookassa"` вызывает `POST https://api.yookassa.ru/v3/payments` (Basic Auth, `Idempotence-Key = order.id`, `capture: true`, `confirmation.type = redirect`, `metadata.order_id`), возвращает `payment_url`, клиент открывает страницу оплаты.
- Webhook ЮKassa: `POST /api/wallet/webhook/yookassa` (в личном кабинете ЮKassa → «Интеграция → HTTP-уведомления», события `payment.succeeded`, `payment.canceled`, `refund.succeeded`). Уведомления не имеют HMAC-подписи, поэтому подлинность **всегда перепроверяется серверным `GET /v3/payments/{id}`** (статус, `paid`, сумма, валюта, `metadata.order_id`), опционально + IP-allowlist. Всегда отвечаем HTTP 200, начисление идемпотентно по `provider_transaction_id = payment.id`.
- Возврат админом (`/api/wallet/refund`) вызывает `POST /v3/refunds` с `Idempotence-Key = refund_id` и корректирует кошелёк.

Перед боевым включением нужно отдельное согласование с ЮKassa на продажу внутриигровой виртуальной валюты и настройка чеков 54-ФЗ.

## 5. Инструкция по запуску

1. Задать env выше на Render, задать цены в `COIN_PACKAGES_CONFIG`.
2. Установить Telegram webhook: `TELEGRAM_WEBHOOK_URL=... TELEGRAM_WEBHOOK_SECRET=... python bot.py` (или вручную через `setWebhook`).
3. Проверить `/api/ping` и `/api/wallet` с сессией.
4. Для локальных тестов: `WALLET_SANDBOX=1 COIN_PACKAGES_CONFIG=... python server.py`.

## 6. Результаты тестирования (тестовая среда)

- `wallet_unit_tests.py` **22/22** — единый `user_id`, начисление/списание, журнал, отказ при недостатке, пакеты, заказ, двойной webhook/charge, привязка, возвраты (включая потраченные монеты).
- `wallet_api_tests.py` **28/28** — Web-сессия, защита API, подмена баланса, подпись webhook, сумма/валюта, двойной webhook, HMAC `initData`, `pre_checkout_query`, `successful_payment`, повтор Telegram Update, `/terms`, `/paysupport`, привязка, админский возврат и `refundStarPayment`.
- `wallet_ui_tests.py` **10/10** — пакеты, sandbox-покупка, история, код привязки, кнопка в настройках, 0 JS-ошибок.
- Полный регресс игры (22 набора) — без изменений механик.

## 6.1. Политика возврата, чеки и масштабирование

- **Возврат при потраченных монетах (`coin_debt`)**: если на момент возврата монет меньше, чем требуется вернуть, баланс обнуляется, разница записывается в `coin_debt`, возврат получает статус `manual_review` и попадает в очередь `/api/wallet/disputes` (админский `X-Wallet-Admin`). Пока долг не погашен, траты (кейсы) заблокированы; новые начисления сначала гасят долг; администратор может списать долг через `{"refund_id": ..., "forgive": true}`.
- **Email и чеки 54-ФЗ**: `/api/wallet/email` сохраняет email покупателя; при `YOOKASSA_RECEIPT=1` адаптер передаёт `receipt` с `customer.email`, `payment_subject=service`, `payment_mode=full_payment` и опциональным `vat_code` (`YOOKASSA_VAT_CODE`, для самозанятого можно не указывать).
- **Политика конфиденциальности**: `/privacy.html`, ссылка с `/legal.html`.
- **Масштабирование БД**: `migrations/wallet.sql` — готовые таблицы PostgreSQL, индексы, уникальные ограничения и атомарная функция `wallet_apply(...)` с `SELECT ... FOR UPDATE` (переключение с JSONB-документов на реляционную схему при росте нагрузки).

## 6.2. Проверка Telegram Stars на проде

1. Задать env `TELEGRAM_WEBHOOK_URL=https://monopoly-webapp-7mm6.onrender.com/tg/webhook`, `TELEGRAM_WEBHOOK_SECRET`, `WALLET_ADMIN_TOKEN`.
2. Запустить `python bot.py` с теми же env (`setWebhook` с `message`, `pre_checkout_query`).
3. Открыть Mini App кнопкой бота → кошелёк → купить 1 000 монет за 25 ⭐ → проверить `/api/wallet` и «Историю».
4. Админский возврат `/api/wallet/refund` с `X-Wallet-Admin` вызовет `refundStarPayment`.

## 6.5. Подарочные коды и админ-панель

Вкладка «Привязка» кошелька заменена на **«Подарочные коды»** (старый UI привязки Web↔Telegram удалён; серверные эндпоинты `/api/wallet/link*` сохранены для совместимости).

- `gift_codes.py` → `GiftCodeService`: одноразовые (`max_activations=1`), многоразовые (`>1`) и безлимитные (`0`) коды; срок действия, активность, архив, список активаций (пользователь + время). Проверки и начисление выполняются атомарно под общим `RLock` CoinWalletService, начисление идёт в `coin_wallets` и `coin_ledger` (`operation_type='gift_code'`). Один пользователь не может активировать один код повторно; лимит попыток 10/60 с на пользователя.
- `POST /api/wallet/gift/redeem` `{key, session, code}` — активация, возвращает точные сообщения из ТЗ.
- `POST /api/wallet/gift/admin` с заголовком `X-Wallet-Admin` — `list`, `create`, `update`, `archive`, `redemptions`.
- **Control Panel**: `/admin.html` (или `/admin`) — единая панель по `WALLET_ADMIN_TOKEN`, объединяющая **только реально существующие** модули: Dashboard (метрики, график по дням, последние операции и действия админов), Пользователи (поиск, профиль, корректировка баланса с обязательной причиной), Экономика (журнал, пакеты, массовая корректировка), Подарочные коды, Матчи и комнаты, Контент (каталог баннеров/кубиков/кейсов и привязки фото), Достижения и задания, Лог действий, Система. Все мутации идут через `POST /api/admin` (`admin_panel.py`) и пишутся в `wallet:admin_log`. Разделов, которых нет в игре (роли/RBAC, блокировки, предупреждения, магазин предметов, события, рассылки, отложенные публикации), намеренно **не создано**.

## 7. Нерешённые вопросы

1. **Тестовый и боевой магазин ЮKassa**: получить `shopId`/`secretKey`, согласовать продажу виртуальной валюты и чеки 54-ФЗ, зарегистрировать webhook URL и провести реальный тестовый платёж.
2. **Реальные тестовые платежи** в Telegram Stars и у Web-провайдера ещё не проводились: до этого система НЕ считается готовой к production.
3. **Политика споров** при возврате уже потраченных монет: текущая реализация не уводит баланс в минус и помечает возврат `manual_review`; нужен регламент администратора.
4. **Несколько одновременных инстансов**: CAS обеспечивает версионирование, но при высокой конкуренции возможны ретраи; для коммерческой нагрузки желательна реляционная БД с транзакциями и уникальными ограничениями вместо JSONB-документов.
