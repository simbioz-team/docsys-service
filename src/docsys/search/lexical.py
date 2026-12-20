"""Статистика BM25: длина и частоты в каждом фрагменте действующей редакции."""

import re
from collections import Counter
from dataclasses import dataclass
from io import StringIO

from markdown_it import MarkdownIt

from docsys.markdown.importer import ImportedMarkdown


@dataclass(frozen=True)
class Chunk:
    section_id: str | None
    start_line: int
    length: int
    frequencies: dict[str, int]


@dataclass(frozen=True)
class Relation:
    section_id: str | None
    href: str


def index(markdown: ImportedMarkdown) -> tuple[list[Chunk], list[Relation]]:
    """Один фрагмент на собственный текст раздела, вводный текст — отдельно.

    Разбираем весь документ разом: определения ссылок могут быть в другом разделе.
    """
    lines = StringIO(markdown.source.decode("utf-8-sig"), newline="").readlines()
    start = 0
    if lines and lines[0].rstrip() == "---":
        start = next(
            (i + 1 for i in range(1, len(lines)) if lines[i].rstrip() in ("---", "...")), 0
        )
    chunks: list[Chunk] = []
    relations: list[Relation] = []
    headings = {section.heading_line: section.section_id for section in markdown.sections}
    section_id = None
    start_line = start + 1
    counts: Counter[str] = Counter()

    def flush() -> None:
        if counts:
            chunks.append(Chunk(section_id, start_line, counts.total(), dict(counts)))
            counts.clear()

    for token in MarkdownIt("gfm-like", {"linkify": False}).parse("".join(lines[start:])):
        if token.type == "heading_open" and token.map is not None:
            flush()
            start_line = start + token.map[0] + 1
            section_id = headings[start_line]
        for item in token.children or [token]:
            if item.type == "link_open":
                relations.append(Relation(section_id, str(item.attrs["href"])))
            elif item.type in ("text", "code_inline", "code_block", "fence", "image"):
                counts.update(re.findall(r"\w+", item.content.casefold()))
    flush()
    return chunks, relations
