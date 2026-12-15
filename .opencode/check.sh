#!/usr/bin/env bash
# Единственная команда, дающая честный pass/fail.
# Её вызывает гейт хода плагина muagba-base и она же гоняется в CI.
#
# Две части (ADR-0015, вопрос В6.9). Гейт хода передаёт
# MUAGBA_GATE_EVENT=Stop|SubagentStop — тогда идёт быстрая часть: то, что
# ловит большинство ошибок за секунды (линтер, типы, документы). Полная —
# без MUAGBA_GATE_EVENT: вручную, перед слиянием и в CI на PR. Поделил —
# CI на pull_request обязан звать этот файл без MUAGBA_GATE_EVENT, это
# сверяет проба check.split. Быстрой цели нет — гейт гоняет полную, как
# раньше.
#
# Параллельные прогоны в одном дереве (гейт и фоновый прогон агента) не
# должны делить ничего изменяемого: покрытие — в файл на запуск
# (COVERAGE_FILE=.coverage.$$ или параллельный режим), тестовая база — с
# уникальным именем, серверы тестов (API, dev-сервер, браузерные наборы) —
# на свободном порту, выбранном при запуске, а не на зашитом или
# вычисленном из пути дерева: у narta гейт и фоновый прогон исполнителя
# в одном дереве четыре раза столкнулись на порту набора вёрстки. Иначе
# проверка краснеет при зелёных тестах.
#
# Что изменилось с последнего зелёного прогона гейта в этом дереве, гейт
# передаёт сам: MUAGBA_GATE_CHANGED — файл со списком путей (по строке),
# MUAGBA_GATE_BASE — то проверенное дерево git. По нему решай не только
# дорогие шаги, а каждую группу: линт и типы части кода — по её каталогу
# (gate_touches ниже), а не по всей ветке. Иначе коммит одного документа
# гоняет всю быструю часть: у narta 06.11 обсуждение спеки стоило ~50 с на
# каждый ответ, а фронтенд, неизменный с прошлого зелёного, проверялся
# каждый раз. Нет переменной (первый прогон в дереве, полная проверка,
# CI) — gate_touches говорит «да».
#
# Ход координатора (Stop) засчитывает зелёное исполнителя (SubagentStop) на
# том же дереве, обратное — нет. Значит, часть Stop не шире SubagentStop.
#
# Третий режим — `--ready`: локальный набор «фича готова» (ADR-0021 базы,
# docs/workflow.md → «Конвейер поставки»). Не полный набор, а то, что
# дёшево и ловит большую часть: быстрая часть, тесты затронутого без
# тяжёлых, тесты своих миграций — цель check-ready. Полная проверка — в CI
# до слияния, отметки ставит только он. Полная и --ready идут через
# .opencode/heavy-slot: на машине не больше двух тяжёлых прогонов разом.
#
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1

. .opencode/check-run.sh || exit 1

# gate_only <префикс…> — менялись только пути под этими префиксами (и
# хоть что-то менялось). Без сведений от гейта — нет.
gate_only() {
  [ -n "${MUAGBA_GATE_CHANGED:-}" ] && [ -s "$MUAGBA_GATE_CHANGED" ] || return 1
  local path p hit
  while IFS= read -r path; do
    hit=
    for p in "$@"; do case "$path" in "$p"*) hit=1 ;; esac; done
    [ -n "$hit" ] || return 1
  done < "$MUAGBA_GATE_CHANGED"
  return 0
}

# До Э11 незаполненные разделы рамок — предупреждения.
run python3 .opencode/check-frames.py --soft
DOCSYS="${DOCSYS_HOME:-}"
if [ -z "$DOCSYS" ] && [ -s .opencode/docsys-home ]; then
  DOCSYS=$(head -n 1 .opencode/docsys-home)
fi
if [ -z "$DOCSYS" ] || [ ! -f "$DOCSYS/scripts/check_docs.py" ]; then
  common=$(git rev-parse --path-format=absolute --git-common-dir) || exit 1
  DOCSYS="$(dirname "$common")/../docsys-opencode"
fi
run python3 "$DOCSYS/scripts/check_docs.py"
run python3 .opencode/check-codes.py
if [ -n "${MUAGBA_GATE_EVENT:-}" ] && gate_only docs/ specs/; then
  exit 0
fi

run uv lock --check
run uv run --frozen ruff check src tests/unit tests/integration
run uv run --frozen ruff format --check src tests/unit tests/integration
run uv run --frozen mypy src tests/unit tests/integration
run uv run --frozen pytest -q tests/unit
run ./.opencode/heavy-slot -- npm --prefix frontend run typecheck
if [ -n "${MUAGBA_GATE_EVENT:-}" ]; then
  exit 0
fi

run ./.opencode/heavy-slot -- uv run --frozen pytest -q tests/integration
run_label "Vite build + Playwright e2e" ./.opencode/heavy-slot -- npm --prefix frontend test
