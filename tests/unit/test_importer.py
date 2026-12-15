import pytest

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
