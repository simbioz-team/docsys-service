# Задачи 001

T001 → T007 → T008 ∥ T003 → T009 → T010 ∥ T011 → T015 → T012 → T013 → T014 ∥ T002 → T004 → T005 → T006.

T001 — изолированная
инфраструктурная проверка Э7б на основании ADR-022–023, 042.
До решения вопросов и ревью спецификации внешние операции не включать.

- [ ] T001 Закреплять и читать байты редакции серверным Git → после GC обе редакции точны; повторный ID не меняет текст, чужие ключи не читаются. [R1]
  Файлы: src/docsys/storage/__init__.py, src/docsys/storage/git.py, tests/unit/test_git.py
  Сущность: revision
- [ ] T007 Подготовить миграции → Alembic подключается к пустой тестовой PostgreSQL 17 через psycopg, не требует пароля в конфигурации и не выдаёт приложению права владельца. [R7]
  Файлы: pyproject.toml, uv.lock, alembic.ini, src/docsys/storage/migrations/env.py, src/docsys/storage/migrations/script.py.mako, tests/unit/test_migration_env.py
- [ ] T008 Включить в полный check.sh интеграционные тесты на одноразовой PostgreSQL 17 → реальная проба Alembic проходит, намеренная ошибка теста останавливает прогон. [R7, R9]
  Файлы: .opencode/check.sh, tests/integration/conftest.py, tests/integration/test_migrations.py
- [ ] T010 Проверить политику доступа → ближайшее явное решение по действию, приоритет запрета, основная категория, обе ветви наследования, доступ к черновику и пересечение при делегировании проверены без БД. [R3, R4, R8, R10, R11]
  Файлы: src/docsys/domain/access.py, tests/unit/test_access.py
  Сущность: permission, role_assignment, delegation
- [ ] T011 Разделить роли PostgreSQL → мигратор и приложение подключаются отдельно; приложение не владеет таблицами, не обходит RLS и не получает секрет мигратора. [R4, R7, R10]
  Файлы: deploy/init-db.sql, compose.yaml, deploy/Dockerfile, .dockerignore, tests/integration/conftest.py, tests/integration/test_migrations.py
- [ ] T015 Проверять роли при каждом запуске по ADR-047 → повтор новой установки после ошибки секретов успешен на том же томе, небезопасная существующая БД не готова и не изменяется автоматически, диагностика без мигратора работает. [R4, R7, R10]
  Файлы: compose.yaml, deploy/init-db.sql, deploy/check-db.sh, deploy/Dockerfile, .dockerignore, src/docsys/api/main.py, tests/unit/test_health.py, tests/integration/conftest.py, tests/integration/test_migrations.py, README.md
- [ ] T012 Создать схему доступа → Alembic с нуля создаёт компании, учётные записи, роли, назначения, области, документы, токены, сессии и делегирование. Межфирменные связи исключены, доступ приложения по умолчанию закрыт. [R4, R7, R8, R10]
  Файлы: src/docsys/storage/migrations/versions/, tests/integration/test_access_schema.py
  Миграция: первая схема доступа PostgreSQL
- [ ] T013 Реализовать идентификацию → проверка пароля, серверной сессии и отдельных токенов; подмена ID не работает, отзыв одного токена не затрагивает второй. [R7, R8]
  Файлы: src/docsys/api/auth.py, src/docsys/storage/identity.py, tests/integration/test_identity.py
- [ ] T014 Установить первого владельца → два конкурентных запуска и повтор оставляют одного первого владельца с исходным паролем. [R7]
  Файлы: src/docsys/storage/bootstrap.py, tests/integration/test_bootstrap.py, compose.yaml, deploy/Dockerfile
- [ ] T002 Проверить полномочия и RLS → контрольные случаи плана проходят под ролью приложения, отказ до Git и кешей, контекст не переносится между запросами. [R2, R3, R4, R8, R10, R11]
  Файлы: src/docsys/storage/migrations/versions/, src/docsys/storage/access.py, tests/integration/test_access.py
  Миграция: политики доступа PostgreSQL
- [ ] T003 Разобрать Markdown → перенос и переименование сохраняют ID, дубли дают номера строк, ложные заголовки исключены, заявленный статус отделён. [R2, R6]
  Файлы: src/docsys/markdown/importer.py, tests/unit/test_importer.py, pyproject.toml, uv.lock
- [ ] T009 Сохранить структуру заголовков в списках внутри цитат → `>1234. # B` остаётся заголовком с тем же ID при повторном импорте. [R6]
  Файлы: src/docsys/markdown/importer.py, tests/unit/test_importer.py
- [ ] T004 Сохранить черновик и утвердить последнюю редакцию → проверить полный откат по R9 и совместное восстановление Git и БД. [R1, R2, R3, R5, R9, R11]
  Файлы: src/docsys/domain/documents.py, src/docsys/storage/publication.py, src/docsys/search/lexical.py, src/docsys/storage/migrations/versions/, tests/integration/test_publication.py, tests/integration/test_restore.py
  Миграция: редакции, утверждения, связи и индекс
  Сущность: document, revision, approval
- [ ] T005 Открыть REST и SSE → документ и раздел с ID редакции читаются без поиска, переподключение перепроверяет права. [R3, R4, R5, R6, R8, R10, R11]
  Файлы: src/docsys/api/main.py, src/docsys/api/documents.py, src/docsys/api/codes.json, tests/integration/test_documents.py
- [ ] T006 Показать редакцию в браузере → после отзыва очистить представление и кеш, включая переподключение SSE. [R4, R11]
  Файлы: frontend/src/main.tsx, frontend/src/Document.tsx, frontend/tests/document.spec.ts
