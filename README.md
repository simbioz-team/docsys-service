# Docsys

Самостоятельный сервис проектных знаний для людей и агентов. На этапе Э5
доступна локальная диагностика PostgreSQL и Git с обновлениями через SSE.

## Быстрый старт

Для этих команд нужны Docker, Compose v2 и Python 3 для `heavy-slot`. Задайте в `.env` пароль
`POSTGRES_PASSWORD` по образцу `.env.example`. На первой сборке нужен интернет.

```bash
./.opencode/docsys-local up
./.opencode/docsys-local port
```

Откройте показанный адрес с `http://`. Подробности и проверка восстановления
соединения — в [рецепте запуска](.opencode/skills/run-docsys/SKILL.md).
`./.opencode/docsys-local status` показывает состояние стенда, `logs` —
последние строки журнала, `down` — останавливает стенд с сохранением тома.

### Готовность PostgreSQL и восстановление

Для одной диагностики оставьте `DOCSYS_MIGRATOR_PASSWORD` незаданным.
Для установки с миграциями **до первого запуска** задайте также этот секрет
и передавайте его при каждом старте `db`. Приложение получает только
`POSTGRES_PASSWORD`. Используйте два независимо сгенерированных пароля:
разные написания Unicode могут совпадать для PostgreSQL.

На новом томе сначала проверяются входы во временном кластере без TCP.
Если проверка отклонила пароли, исправьте их и повторите запуск на том же
томе. На существующем томе смена переменных не меняет пароли, не создаёт
ролей и не переводит диагностику в режим миграций. При каждом старте `db`
проверяет права и входы. `pg_isready` сам по себе не означает готовность
Docsys. При нарушении разделения ролей `db` остаётся `unhealthy`.

Если **существующий** кластер не готов, действия владельца:

1. Остановите приложение (`docker compose stop app`), не запускайте миграции.
   Сохраните резервную копию БД с ролями и правами. **Не удаляйте том.**
2. Сверьте режим установки и переменные с защищённым хранилищем. Не публикуйте
   вывод `docker compose config`. Для проверки работающего, но неготового
   кластера войдите локально: `docker compose exec -u postgres db psql -X -d docsys`.
   Посмотрите `\du`, `\l+ docsys`, `\dn+ public` и `\dt *.*`.
3. Восстановите отсутствующие роли и права из проверенной копии. Если
   прежняя первичная установка оставила пустую БД без ролей, создайте
   недостающие роли через `CREATE ROLE docsys LOGIN` и, для миграций,
   `CREATE ROLE docsys_migrator LOGIN`. Примените соответствующие `REVOKE`
   и `GRANT` из [сценария установки](deploy/init-db.sql), не запускайте
   весь файл повторно. Роли не должны иметь административных атрибутов,
   `BYPASSRLS` или членства в других ролях. У `docsys` есть `CONNECT` и
   `USAGE`, нет владения таблицами, `CREATE` и `TEMP`. Создавать таблицы
   в `public` и владеть ими должен `docsys_migrator` (кроме диагностики).
4. Для новых ролей или при совпадении паролей задайте их через `\password docsys`
   и `\password docsys_migrator` для установленного мигратора. Обновите
   секреты запуска. Не передавайте пароли в командной строке или тексте SQL.
5. Выполните `./.opencode/heavy-slot -- docker compose up --wait db`.
   Только после `healthy` возобновите запуск приложения.

## Окружение разработки

Для работы с документацией нужны Git, Bash и Python 3. Для агентских команд
откройте OpenCode в корне проекта. OpenCode загружает MUAGBA из
`github:simbioz-team/muagba-opencode`. Плагин документации нужен рядом:
`../docsys-opencode` (в CI используется `f3663e3`). База для PR сервиса —
`service-main`. Ветка `main` содержит отдельную историю плагина.

```bash
opencode plugin list
python3 "$(.opencode/plugin-root)/scripts/setup_state.py" --json
python3 ../docsys-opencode/scripts/rebuild_registries.py
```

Для разработки сервера нужны Python 3.14 и uv. Для интерфейса — Node.js
24 и npm. Браузерные тесты используют установленный Google Chrome.
Для оценки готовности проекта используйте `setup_state.py`.

```bash
uv sync --frozen
npm --prefix frontend ci --no-fund --no-audit
POSTGRES_PASSWORD=config-only docker compose pull db
./.opencode/check.sh
```

Полный прогон включает проверки документов и кодов ответа, Ruff, mypy,
pytest, типы TypeScript, сборку Vite и Playwright. Браузерные тесты
используют тестовый поток событий и ответы API. Интеграционные тесты
поднимают одноразовые PostgreSQL 17 в Docker с `--pull never`. Значение
`config-only` нужно только для разбора Compose при загрузке образа.
Если Docker исчерпал пул подсетей, задайте `DOCSYS_TEST_NETWORK_POOL`
для запуска `check.sh`: выберите свободный частный диапазон `/24` или
крупнее. Каждый стенд получает отдельную `/28`. Для одновременных
прогонов используйте разные диапазоны.

Для проверки старта из уже собранного образа без внешней сети:

```bash
DOCSYS_TEST_IMAGE="$(./.opencode/docsys-local image)" \
  ./.opencode/heavy-slot -- bash tests/offline-installation.sh
```

Тест создаёт изолированный проект Compose с временной БД. Проверяет
готовность API, доступность PostgreSQL, Git CLI и выдачу HTML.

## Миграции PostgreSQL для разработки

Из корня репозитория подключайтесь к отдельной тестовой БД PostgreSQL 17.
Задайте в окружении процесса `DOCSYS_MIGRATOR_HOST`, `DOCSYS_MIGRATOR_PORT`,
`DOCSYS_MIGRATOR_DATABASE`, `DOCSYS_MIGRATOR_USER` и `DOCSYS_MIGRATOR_PASSWORD`.
Для миграций нужна отдельная роль с правом создавать объекты в целевой схеме.
Приложение использует свою непривилегированную роль.

```bash
uv run --frozen alembic current
uv run --frozen alembic upgrade head
uv run --frozen alembic current
```

До появления первой миграции `current` не выводит номер редакции.
Параметры подключения приложения `PG*` не заменяют настройки мигратора.

## Документы

| Что | Где |
|---|---|
| Правила для агентов | `AGENTS.md` |
| Принципы, которые нельзя нарушать | `docs/constitution.md` |
| Что значит «готово» | `docs/definition-of-done.md` |
| Стек и запреты | `docs/tech-stack.md` |
| Раскладка репозитория | `docs/structure.md` |
| Продукт | `docs/product/` |
| Концепция и решения владельца | [Design Canvas](specs/design-canvas--docsys.md) |
| Исходный снимок для Muagba | [15.12.2026](docs/sources/docsys-l1.md) |
| Настройка Muagba | [Ответы](specs/muagba-answers.md) · [Отчёт и следующий шаг](specs/muagba-review.md) |

## Разработка

Артефакты фич — в `specs/`. Каким конвейером они пишутся и чем проверяется
их форма, объявлено в `specs/README.md`, раздел «Конвейер фич».
