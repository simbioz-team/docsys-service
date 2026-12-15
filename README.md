# Docsys

Самостоятельный сервис проектных знаний для людей и агентов. На этапе Э5
доступна локальная диагностика PostgreSQL и Git с обновлениями через SSE.

## Быстрый старт

Для запуска приложения нужны Docker и Compose v2. Задайте в `.env` пароль
`POSTGRES_PASSWORD` по образцу `.env.example`. На первой сборке нужен интернет.

```bash
./.opencode/heavy-slot -- docker compose up --build --wait
docker compose port app 8000
```

Откройте показанный адрес с `http://`. Подробности и проверка восстановления
соединения — в [рецепте запуска](.opencode/skills/run-docsys/SKILL.md).

## Окружение разработки

Для работы с документацией нужны Git, Bash и Python 3. Для агентских команд
откройте OpenCode в корне проекта. Конфигурация ожидает рядом два каталога:
`../muagba-opencode` (проверено на v0.3.4) и `../docsys-opencode` (локальный
снимок 0.5.0, `55c8678`). Наличие тегов на удалённом сервере не предполагается.

```bash
opencode plugin list
python3 ../muagba-opencode/scripts/setup_state.py --json
python3 ../docsys-opencode/scripts/rebuild_registries.py
./.opencode/check.sh
```

Для разработки сервера нужны Python 3.14 и uv. Для интерфейса — Node.js
24 и npm. Для оценки готовности проекта используйте `setup_state.py`.

```bash
uv sync --frozen
npm --prefix frontend ci --no-fund --no-audit
uv run --frozen pytest -q
```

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
