---
name: run-docsys
description: Запустить локальную диагностику Docsys через Docker Compose, проверить API и обновление страницы при потере связи с тестовой БД.
---

# Локальный запуск Docsys

Из корня репозитория, с Docker Engine и Compose v2. Для первой сборки
нужен доступ к реестрам образов и пакетов. Защищённый `.env` заполняет
владелец по `.env.example`: `POSTGRES_PASSWORD` — пароль роли `docsys`.
При повторном старте с тем же томом нужен тот же пароль.

Для одноразовой проверки в новой оболочке вместо `.env` можно изолировать
прогон уникальным именем и паролем, не печатая его:

```bash
export COMPOSE_PROJECT_NAME="docsys-test-$(openssl rand -hex 6)"
export POSTGRES_PASSWORD="$(openssl rand -hex 32)"
```

```bash
./.opencode/heavy-slot -- docker compose up --build --wait
docker compose port app 8000
curl -fsS "http://$(docker compose port app 8000)/api/health"
```

По умолчанию Docker назначает свободный порт на 127.0.0.1. Для фиксированного
задать `DOCSYS_PORT`. Открыть в браузере `http://` и адрес из `port`.
Готовность: HTTP 200, `installation.ready`, оба флага истинны и на странице
«Все компоненты доступны». Git проверяется запуском CLI, PostgreSQL — SQL-запросом
от роли без прав суперпользователя. Документов и учётных записей в этой пробе нет.

## Проверка обновлений

Фикстура — новая пустая БД в отдельном проекте Compose. Первый запуск создаёт
роль через `deploy/init-db.sql`. Для повторения с чистой БД выбрать новое
имя проекта. Отключать БД только в своём тестовом экземпляре.

1. Открыть страницу через Playwright MCP и записать `performance.timeOrigin`.
2. `docker compose stop db` — дождаться «PostgreSQL: Недоступен» и HTTP 503.
3. `docker compose start db` — дождаться восстановления обоих компонентов
   и HTTP 200. Не обновлять вкладку: `performance.timeOrigin` не меняется.

## Логи и остановка

```bash
docker compose logs --tail 50 app db
docker compose down
```

Том БД сохраняется. Для запуска с уже собранным образом без сети использовать
`docker compose up --no-build --pull never --wait` в том же проекте.
