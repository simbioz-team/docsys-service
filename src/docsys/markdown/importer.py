"""Разбор одного исходника без обращения к хранилищу и без публикации."""

import re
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


def import_markdown(source: bytes) -> ImportedMarkdown:
    """Вставить только недостающие комментарии, сохранив байты остальных строк."""
    lines = StringIO(source.decode("utf-8"), newline="").readlines()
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
                # Комментарий не должен разрывать цитату или вложенный список.
                prefix = line[: len(line) - len(line.lstrip(" \t>"))]
                output.append(f"{prefix}<!-- section: {section_id} -->{eol}")
            sections.append(Section(section_id, headings[index], len(output) + 1))
        output.append(line)
    return ImportedMarkdown("".join(output).encode("utf-8"), tuple(sections), declared_status)
