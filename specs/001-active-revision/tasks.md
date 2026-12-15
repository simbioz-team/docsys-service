# Задачи 001

T001 → T002 → T003 → T004 → T005 → T006. T002 и T003 меняют общий lock-файл.
T001 — изолированная
инфраструктурная проверка Э7б на основании ADR-022–023, 042.
До решения вопросов и ревью спецификации внешние операции не включать.

- [ ] T001 Закреплять и читать байты редакции серверным Git → после GC обе редакции точны; повторный ID не меняет текст, чужие ключи не читаются. [R1]
  Файлы: src/docsys/storage/__init__.py, src/docsys/storage/git.py, tests/unit/test_git.py
  Сущность: revision
- [ ] T002 Создать схему и проверку полномочий → отзыв запрещает новое чтение до доступа к Git. [R2, R3, R4]
  Файлы: src/docsys/storage/migrations/, src/docsys/domain/access.py, src/docsys/api/auth.py, tests/unit/test_access.py, compose.yaml, pyproject.toml, uv.lock
  Миграция: первая схема PostgreSQL
- [ ] T003 Разобрать Markdown → сохранены ID и отделён заявленный статус. [R2, R6]
  Файлы: src/docsys/markdown/importer.py, tests/unit/test_importer.py, pyproject.toml, uv.lock
- [ ] T004 Сохранить черновик и утвердить редакцию → конфликт или отказ не меняет публикацию. [R1, R2, R3, R5]
  Файлы: src/docsys/domain/documents.py, src/docsys/storage/publication.py, tests/integration/test_publication.py
  Сущность: document, revision, approval
- [ ] T005 Открыть REST и SSE → та же ссылка выдаёт только разрешённую редакцию. [R3, R4, R6]
  Файлы: src/docsys/api/main.py, src/docsys/api/documents.py, src/docsys/api/codes.json, tests/integration/test_documents.py
- [ ] T006 Показать редакцию в браузере → после отзыва очистить представление и кеш. [R4]
  Файлы: frontend/src/main.tsx, frontend/src/Document.tsx, frontend/tests/document.spec.ts
