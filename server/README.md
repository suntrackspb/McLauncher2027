# McLauncher2027 backend

FastAPI-бэкенд лаунчера: свои аккаунты (bcrypt) + Yggdrasil-совместимая сессия
(`hasJoined`/`join`/`profile`) для скинов, плюс манифест обязательных/опциональных модов.

Поведение `session`-эндпоинтов сверено с рабочей PHP-версией
(`older_projects/authlib_skinfix_by_TaoGunner-2`), но без её проблем — bcrypt вместо
MD5, параметризованные запросы через SQLAlchemy ORM вместо конкатенации строк.

## Запуск для разработки

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
alembic upgrade head
uvicorn app.main:app --reload
```

## Тесты

```bash
python -m pytest -q
```

## Продакшен

```bash
docker compose up --build
```

## Эндпоинты (v1)

- `POST /api/v1/auth/register` / `POST /api/v1/auth/login`
- `GET /api/v1/hasJoined`, `POST /api/v1/join`, `GET /api/v1/profile` — Yggdrasil-сессия
- `GET /api/v1/mods/manifest` — обязательные моды (`loader`, `mc_version`)
- `GET /api/v1/mods/optional` — каталог опциональных модов
- `GET /api/v1/launcher/version` — тег и ZIP из GitHub Releases, ссылки на апдейтер из настроек админки
- `GET/PUT /api/v1/admin/launcher/updater` — ссылки на апдейтеры Windows и macOS (Bearer-токен)
- `POST /api/v1/players/me/skin`, `.../cape` — загрузка скина/плаща (multipart:
  `uuid`+`access_token`+`file`), отдаются через `/textures/{skin|cape}/{hash}.png`
- `POST /api/v1/admin/login` — пароль → JWT (12ч); `GET/POST /api/v1/admin/mods`,
  `DELETE /api/v1/admin/mods/{id}` — управление списком модов (Bearer-токен),
  загруженные jar-файлы отдаются через `/mod-files/{hash}.jar`. Пароль
  администратора — `ADMIN_PASSWORD` в `.env`, либо генерируется при первом
  запуске и печатается в консоль (см. `app/core/admin_auth.py`)

Полная OpenAPI-схема — на `/docs` после запуска.

## Пока не реализовано (см. `../DEV_PLAN.md`)

- Хранение и отдача скинов/плащей (сейчас `textures` в профиле всегда пустой).

## Управление пользователями

В разделе `/admin/#/players` можно найти аккаунт по нику или UUID, сменить
пароль без старого, заблокировать, разблокировать или удалить аккаунт.
Доступ к API требует JWT администратора.

- `GET /api/v1/admin/players` — фильтры `q`, `blocked`, пагинация `offset` и `limit`.
- `GET/PUT /api/v1/admin/players/registration` — поле `enabled` управляет регистрацией.
  По умолчанию регистрация открыта. Закрытие не мешает входу существующих игроков.
- `PATCH /api/v1/admin/players/{uuid}` — поле `is_blocked`.
- `PUT /api/v1/admin/players/{uuid}/password` — поле `password` с новым паролем.
- `DELETE /api/v1/admin/players/{uuid}` — удаление аккаунта.

Смена пароля и блокировка отзывают токен и сбрасывают подтверждение входа.
Они не отключают игрока от уже запущенной игры. Блокировка сохраняет ник.
Удаление освобождает ник, но сохраняет данные мира. При регистрации с тем же
написанием ника новый аккаунт получит тот же UUID и может унаследовать прогресс.

Перед запуском обновлённого сервера примените `alembic upgrade head`.
В штатном Docker-образе миграция выполняется при старте.
