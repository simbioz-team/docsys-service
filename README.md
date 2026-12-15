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

## Окружение разработки

Для работы с документацией нужны Git, Bash и Python 3. Для агентских команд
откройте OpenCode в корне проекта. Конфигурация ожидает рядом два каталога:
`../muagba-opencode` (проверено на v0.3.4) и `../docsys-opencode` (локальный
снимок 0.5.0, `55c8678`). Наличие тегов на удалённом сервере не предполагается.

```bash
opencode plugin list
python3 ../muagba-opencode/scripts/setup_state.py --json
python3 ../docsys-opencode/scripts/rebuild_registries.py
```

Для разработки сервера нужны Python 3.14 и uv. Для интерфейса — Node.js
24 и npm. Браузерные тесты используют установленный Google Chrome.
Для оценки готовности проекта используйте `setup_state.py`.

```bash
uv sync --frozen
npm --prefix frontend ci --no-fund --no-audit
./.opencode/check.sh
```

Полный прогон включает проверки документов и кодов ответа, Ruff, mypy,
pytest, типы TypeScript, сборку Vite и Playwright. Браузерные тесты
используют тестовый поток событий и ответы API. Проверка с настоящей
БД описана отдельно в рецепте запуска.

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
