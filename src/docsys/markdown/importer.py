"""Разбор одного исходника без обращения к хранилищу и без публикации."""

import re
from codecs import BOM_UTF8
from collections import defaultdict
from dataclasses import dataclass
from io import StringIO
from uuid import uuid4

from markdown_it import MarkdownIt
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError


@dataclass(frozen=True)
class Section:
    section_id: str
    level: int
    heading_line: int  # С единицы, в исходнике с добавленными ID.


@dataclass(frozen=True)
class ImportedMarkdown:
    source: bytes
    sections: tuple[Section, ...]
    declared_status: str | None


class DuplicateSectionIds(ValueError):
    def __init__(self, lines: dict[str, tuple[int, ...]]) -> None:
        self.lines = lines
        super().__init__(f"Повтор ID разделов в строках исходника: {lines}")


def _frontmatter(lines: list[str]) -> tuple[int, str | None]:
    if not lines or lines[0].rstrip() != "---":
        return 0, None
    for index in range(1, len(lines)):
        if lines[index].rstrip() not in ("---", "..."):
            continue
        try:
            metadata = YAML(typ="safe").load("".join(lines[1:index]))
        except YAMLError as exc:
            raise ValueError("Ошибка YAML frontmatter") from exc
        status = metadata.get("status") if isinstance(metadata, dict) else None
        return index + 1, status if isinstance(status, str) else None
    return 0, None


def _blocks(lines: list[str], start: int) -> tuple[dict[int, str], dict[int, int]]:
    # Только блочная структура GFM: распознавание URL для неё не требуется.
    parser = MarkdownIt("gfm-like", {"linkify": False})
    comments: dict[int, str] = {}
    headings: dict[int, int] = {}
    occurrences: dict[str, list[int]] = defaultdict(list)
    for token in parser.parse("".join(lines[start:])):
        if token.map is None:
            continue
        line = start + token.map[0]
        if token.type == "heading_open":
            headings[line] = int(token.tag[1:])
        elif token.type == "html_block" and token.map[1] == token.map[0] + 1:
            match = re.fullmatch(r"\s*<!--\s*section:\s*(\S+?)\s*-->\s*", token.content)
            if match:
                section_id = match[1]
                comments[line] = section_id
                occurrences[section_id].append(line + 1)

    duplicates = {key: tuple(rows) for key, rows in occurrences.items() if len(rows) > 1}
    if duplicates:
        raise DuplicateSectionIds(duplicates)
    return comments, headings


_LIST_MARKER = re.compile(r"(?:[-+*]|[0-9]{1,9}[.)])(?=[ \t])")
_INDENT = re.compile(r"[ \t]*")


def _indent_width(indent: str, column: int) -> int:
    start = column
    for char in indent:
        column += 4 - column % 4 if char == "\t" else 1
    return column - start


def _heading_with_comment_prefix(line: str) -> tuple[str, str]:
    # Маркеры остаются на первой строке элемента, заголовок продолжает его
    # с тем же отступом. Знаки цитирования нужны на обеих строках.
    leading = _INDENT.match(line)
    assert leading is not None
    end = leading.end()
    column = _indent_width(leading[0], 0)
    tab_origin = 0
    in_continuation = False
    continuation = [leading[0]]
    comment_indent: tuple[int, int, int] | None = None
    while True:
        is_quote = line.startswith(">", end)
        marker = _LIST_MARKER.match(line, end)
        if not is_quote and marker is None:
            break

        marker_end = end + 1 if marker is None else marker.end()
        indent = _INDENT.match(line, marker_end)
        assert indent is not None
        marker_width = marker_end - end
        after_marker = column + marker_width
        width = _indent_width(indent[0], tab_origin + after_marker)
        if is_quote:
            continuation.append(">")
            continuation.append(" " * width if in_continuation else indent[0])
            # Вложенная цитата меняет базу TAB. Для извлечения строки HTML
            # парсер использует уже новую базу и может захватить маркер списка.
            comment_indent = None
            if tab_origin % 4 and "\t" in indent[0] and _LIST_MARKER.match(line, indent.end()):
                comment_indent = (marker_end, indent.end(), width)
            # Цитата поглощает одну колонку пробела, даже если это часть TAB.
            separator = int(width > 0)
            tab_origin = after_marker + separator
            column = width - separator
        else:
            if line[end - 1 : end] == ">":
                # Иначе цитата поглотит первую колонку отступа списка.
                continuation.append(" ")
            continuation.append(" " * (marker_width + width))
            in_continuation = True
            column = after_marker + width
        end = indent.end()

    prefix = line[:end]
    if comment_indent is not None:
        start, stop, width = comment_indent
        prefix = prefix[:start] + " " * width + prefix[stop:]
    return prefix, "".join(continuation) + line[end:]


def import_markdown(source: bytes) -> ImportedMarkdown:
    """Вставить недостающие комментарии, сохранив содержимое и структуру Markdown."""
    bom = BOM_UTF8 if source.startswith(BOM_UTF8) else b""
    lines = StringIO(source.decode("utf-8-sig"), newline="").readlines()
    start, declared_status = _frontmatter(lines)
    comments, headings = _blocks(lines, start)
    output: list[str] = []
    sections: list[Section] = []
    eol = "\n"
    for index, line in enumerate(lines):
        eol = line[len(line.rstrip("\r\n")) :] or eol
        if index in headings:
            section_id = comments.get(index - 1)
            if section_id is None:
                section_id = uuid4().hex
                prefix, line = _heading_with_comment_prefix(line)
                output.append(f"{prefix}<!-- section: {section_id} -->{eol}")
            sections.append(Section(section_id, headings[index], len(output) + 1))
        output.append(line)
    return ImportedMarkdown(bom + "".join(output).encode("utf-8"), tuple(sections), declared_status)
