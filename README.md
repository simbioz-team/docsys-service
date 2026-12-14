# Docsys

Самостоятельный сервис проектных знаний для людей и агентов. Сейчас идёт
настройка разработки. Запускаемого приложения ещё нет.

## Быстрый старт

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

`check.sh` до Э6 проверяет документы, а незаполненные разделы отмечает
предупреждениями. Для оценки готовности используйте `setup_state.py`.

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
