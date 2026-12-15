---
name: run-docsys
description: Запустить локальную диагностику Docsys через Docker Compose, проверить API и обновление страницы при потере связи с тестовой БД.
---

# Локальный запуск Docsys

Из корня репозитория, с Docker Engine и Compose v2. Для первой сборки
нужен доступ к реестрам образов и пакетов. Защищённый `.env` заполняет
владелец по `.env.example`: `POSTGRES_PASSWORD` — пароль роли `docsys`.
При повторном старте с тем же томом нужен тот же пароль.

Для постоянного локального стенда:

```bash
./.opencode/docsys-local up
./.opencode/docsys-local port
./.opencode/docsys-local health
```

Для одноразовой проверки передай уникальную метку вторым аргументом
каждой команды, а пароль задай в окружении, не печатая его. Пароль нельзя
менять между командами для одной и той же метки.

```bash
./.opencode/docsys-local up review-t015
./.opencode/docsys-local port review-t015
./.opencode/docsys-local health review-t015
```

По умолчанию Docker назначает свободный порт на 127.0.0.1. Для фиксированного
задать `DOCSYS_PORT`. Открыть в браузере `http://` и адрес из `port`.
Готовность: HTTP 200, `installation.ready`, оба флага истинны и на странице
«Все компоненты доступны». Git проверяется запуском CLI, PostgreSQL — SQL-запросом
от роли без прав суперпользователя. Документов и учётных записей в этой пробе нет.

## Проверка обновлений

Фикстура — новая пустая БД в отдельном проекте Compose. Первый запуск создаёт
роль через `deploy/init-db.sql`. Для повторения с чистой БД выбрать новую
метку. В примере ниже `review-t015` — та же метка, что при запуске.

1. Открыть страницу через Playwright MCP и записать `performance.timeOrigin`.
2. `./.opencode/docsys-local db-stop review-t015` — дождаться «PostgreSQL: Недоступен» и HTTP 503.
3. `./.opencode/docsys-local db-start review-t015` — дождаться восстановления обоих компонентов
   и HTTP 200. Не обновлять вкладку: `performance.timeOrigin` не меняется.

## Логи и остановка

```bash
./.opencode/docsys-local status
./.opencode/docsys-local logs
./.opencode/docsys-local down
```

Для пробы передай её метку и в эти команды. `down` сохраняет том БД.
Для запуска с уже собранным образом без внешних загрузок используй
`./.opencode/docsys-local up-offline` с той же меткой, если она была задана.
