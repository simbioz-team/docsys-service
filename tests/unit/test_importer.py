import pytest
from markdown_it import MarkdownIt

from docsys.markdown.importer import DuplicateSectionIds, import_markdown


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_only_missing_comments_change_source(eol: str) -> None:
    before = eol.join(
        [
            "---",
            "status: active  # не утверждение",
            "title: |",
            "  # Не раздел",
            "  <!-- section: kept -->",
            "---",
            "<!-- section: kept -->",
            "# Автор 🐝  ",
            "",
            "````mermaid",
            "```",
            "# Схема",
            "<!-- section: kept -->",
            "````",
            "~~~",
            "Текст",
            "===",
            "~~~",
            "",
            "    # Код",
            "",
            "| A | Б |",
            "|---|---|",
            "| x | е\u0308 |  ",
            "",
            "",
        ]
    )
    after = f"Название{eol}---{eol}конец  "
    result = import_markdown((before + after).encode())
    first, second = result.sections
    assert first.section_id == "kept"
    assert second.section_id and second.section_id != first.section_id
    assert (first.level, second.level) == (1, 2)
    assert (
        result.source == (before + f"<!-- section: {second.section_id} -->{eol}" + after).encode()
    )
    assert import_markdown(result.source) == result


def test_mixed_endings_and_last_heading_without_newline() -> None:
    result = import_markdown(b"# A\r\n## B\n# C")
    a, b, c = (section.section_id for section in result.sections)
    assert len({a, b, c}) == 3
    assert [s.heading_line for s in result.sections] == [2, 4, 6]
    assert (
        result.source
        == (
            f"<!-- section: {a} -->\r\n# A\r\n<!-- section: {b} -->\n## B\n<!-- section: {c} -->\n# C"
        ).encode()
    )
    assert import_markdown(result.source) == result


def test_nested_heading_does_not_turn_into_indented_code() -> None:
    source = b"1. Item\n\n    ## Nested\n\n    ```\n    # Example\n    ```\n"
    result = import_markdown(source)
    (section,) = result.sections
    assert result.source == source.replace(
        b"    ## Nested", f"    <!-- section: {section.section_id} -->\n    ## Nested".encode()
    )
    assert import_markdown(result.source) == result


@pytest.mark.parametrize(
    "source",
    [
        "1. first\n1. # B\n",
        "1. outer\n   1. first\n   1. # B\n1. last\n",
        "1. first\n1. - # B\n   - next\n1. last\n",
        "> - first\n> - 10) ## B\n>   11) next\n",
        "- first\n- Title\n  ===\n",
    ],
)
def test_heading_keeps_list_structure(source: str) -> None:
    parser = MarkdownIt("gfm-like", {"linkify": False})
    result = import_markdown(source.encode())
    (section,) = result.sections
    rendered = parser.render(result.source.decode())
    comment = f"<!-- section: {section.section_id} -->\n"
    assert rendered.count(comment) == 1
    assert rendered.replace(comment, "") == parser.render(source)
    assert import_markdown(result.source) == result


@pytest.mark.parametrize(
    ("prefix", "continuation"),
    [
        (">1234. ", ">" + " " * 7),
        ("> 1234. ", ">" + " " * 7),
        (">>1234. ", ">>" + " " * 7),
        ("> - >1234. ", ">   >" + " " * 7),
        ("- >1. ", "  >" + " " * 4),
        (">- > 1234. ", ">   >" + " " * 7),
    ],
)
def test_heading_keeps_quoted_list_structure(prefix: str, continuation: str) -> None:
    parser = MarkdownIt("gfm-like", {"linkify": False})
    source = f"\ufeff{prefix}# B  \r\n\nText"
    result = import_markdown(source.encode())
    (section,) = result.sections
    assert (section.level, section.heading_line) == (1, 2)
    comment = f"<!-- section: {section.section_id} -->"
    rendered = parser.render(result.source.decode("utf-8-sig"))
    assert rendered.count(comment) == 1
    assert rendered.replace(f"{comment}\n", "") == parser.render(source.removeprefix("\ufeff"))
    assert result.source == f"\ufeff{prefix}{comment}\r\n{continuation}# B  \r\n\nText".encode()
    assert import_markdown(result.source) == result


@pytest.mark.parametrize(
    ("prefix", "comment_prefix"),
    [
        (">1234.\t", None),
        ("> 1234.\t", None),
        (" >\t1234.\t", None),
        (">1234. \t", None),
        ("> 1234)\t ", None),
        (">>+\t", None),
        ("> \t- \t", None),
        ("> -\t>1234.\t", None),
        ("1234.\t>\t-\t", None),
        (">1234.\t-\t", None),
        (">\t 12.\t", None),
        (">\t>\t-\t", ">\t>   -\t"),
        (">\t> \t1) ", ">\t>   1) "),
    ],
)
def test_heading_keeps_tab_indentation_in_quoted_or_nested_lists(
    prefix: str, comment_prefix: str | None
) -> None:
    parser = MarkdownIt("gfm-like", {"linkify": False})
    source = f"{prefix}# B  \r\n\r\nText"
    original_html = parser.render(source)
    assert "<h1>B</h1>" in original_html

    result = import_markdown(("\ufeff" + source).encode())
    (section,) = result.sections
    assert (section.level, section.heading_line) == (1, 2)
    comment = f"<!-- section: {section.section_id} -->"
    rendered = parser.render(result.source.decode("utf-8-sig"))
    assert rendered.count(comment) == 1
    assert rendered.replace(f"{comment}\n", "") == original_html
    first, heading, rest = result.source.split(b"\r\n", 2)
    assert first == f"\ufeff{comment_prefix or prefix}{comment}".encode()
    assert heading.endswith(b"# B  ")
    assert rest == b"\r\nText"
    assert import_markdown(result.source) == result


def test_tab_indentation_in_quoted_list_code_does_not_create_section() -> None:
    source = b"\xef\xbb\xbf>1234.\t    # Code\r\n"
    parser = MarkdownIt("gfm-like", {"linkify": False})
    assert "<pre><code> # Code\n</code></pre>" in parser.render(source.decode("utf-8-sig"))
    result = import_markdown(source)
    assert result.sections == ()
    assert result.source == source


def test_bom_stays_before_frontmatter() -> None:
    metadata = "\ufeff---\nstatus: active\n# YAML\n---\n"
    result = import_markdown((metadata + "# Heading").encode())
    assert result.declared_status == "active"
    (section,) = result.sections
    assert section.heading_line == 6
    assert result.source == f"{metadata}<!-- section: {section.section_id} -->\n# Heading".encode()
    assert import_markdown(result.source) == result


def test_rename_and_move_preserve_section_identity() -> None:
    original = import_markdown(b"# A\n# B\n")
    first, second = original.sections
    lines = original.source.splitlines(keepends=True)
    moved = b"".join(lines[2:] + lines[:1]) + b"## Renamed\n"
    result = import_markdown(moved)
    assert result.source == moved
    assert [s.section_id for s in result.sections] == [second.section_id, first.section_id]


def test_duplicate_ids_report_all_original_comment_lines() -> None:
    source = b"---\r\nstatus: draft\r\n---\r\n# Missing\r\n" + b"".join(
        f"<!-- section: {name} -->\r\n## Title\r\n".encode() for name in "ABABA"
    )
    with pytest.raises(DuplicateSectionIds) as error:
        import_markdown(source)
    assert error.value.lines == {"A": (5, 9, 13), "B": (7, 11)}


def test_active_is_only_a_declaration() -> None:
    source = b"---\nstatus: 'active'\napproved: true\n---\nText"
    result = import_markdown(source)
    assert result.declared_status == "active"
    assert result.source == source
    assert result.sections == ()
    assert import_markdown(b"status: active").declared_status is None


@pytest.mark.parametrize(
    "yaml", ["status: active\nstatus: draft", "status: !!python/name:os.getcwd"]
)
def test_ambiguous_or_unsafe_yaml_is_not_loaded(yaml: str) -> None:
    with pytest.raises(ValueError):
        import_markdown(f"---\n{yaml}\n---\n# A".encode())
