"""Plain text and Markdown extraction (TASK-06.03)."""

import io

import pytest

from app.rag.ingestion.parsed import ExtractionError, ParsedDocument
from app.rag.ingestion.text import (
    EXTRACTION_EMPTY,
    TEXT_INVALID,
    MarkdownParser,
    PlainTextParser,
)


def md(text: str, encoding: str = "utf-8") -> ParsedDocument:
    return MarkdownParser().parse(io.BytesIO(text.encode(encoding)))


def plain(data: bytes) -> ParsedDocument:
    return PlainTextParser().parse(io.BytesIO(data))


def sections(document: ParsedDocument) -> list[tuple[tuple[str, ...], str]]:
    return [(b.heading_path, b.text) for b in document.blocks]


# --- encodings ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [
        "Café € naïve\n# not a heading\n".encode(),
        b"\xef\xbb\xbf" + "Café € naïve\n# not a heading\n".encode(),  # UTF-8 BOM removed
        "﻿Café € naïve\n# not a heading\n".encode("utf-16-le"),  # BOM written first
        "﻿Café € naïve\n# not a heading\n".encode("utf-16-be"),
        "Café € naïve\r\n# not a heading\r\n".encode(),  # Windows line endings
    ],
)
def test_plain_text_in_every_accepted_encoding(data: bytes) -> None:
    document = plain(data)
    assert sections(document) == [((), "Café € naïve\n# not a heading")]


def test_markdown_in_utf16() -> None:
    document = md("﻿# Title\nBody\n", "utf-16-le")
    assert sections(document) == [(("Title",), "Title\nBody")]


def test_invalid_bytes_are_refused() -> None:
    with pytest.raises(ExtractionError) as caught:
        plain("café".encode("cp1252"))
    assert caught.value.code == TEXT_INVALID


@pytest.mark.parametrize("data", [b"", b"   \n\n\t\n"])
def test_empty_text_is_empty(data: bytes) -> None:
    for parser in (PlainTextParser(), MarkdownParser()):
        with pytest.raises(ExtractionError) as caught:
            parser.parse(io.BytesIO(data))
        assert caught.value.code == EXTRACTION_EMPTY


def test_reads_from_the_start_and_leaves_the_file_open() -> None:
    file = io.BytesIO(b"# A\ntext\n")
    file.seek(5)
    MarkdownParser().parse(file)
    assert not file.closed
    file.seek(0)  # still usable afterwards


# --- Markdown headings ----------------------------------------------------------------------


def test_atx_headings_make_section_paths() -> None:
    text = (
        "Intro paragraph.\n\n"
        "# Benefits\n\nOverview.\n\n"
        "## Vacation ##\n\n25 days.\n\n"
        "### Carry-over\nUp to 5 days.\n\n"
        "## Sick leave\nPaid.\n\n"
        "# Conduct\nBe kind.\n"
    )
    assert sections(md(text)) == [
        ((), "Intro paragraph."),
        (("Benefits",), "Benefits\n\nOverview."),
        (("Benefits", "Vacation"), "Vacation\n\n25 days."),
        (("Benefits", "Vacation", "Carry-over"), "Carry-over\nUp to 5 days."),
        (("Benefits", "Sick leave"), "Sick leave\nPaid."),
        (("Conduct",), "Conduct\nBe kind."),
    ]


@pytest.mark.parametrize(
    "line",
    [
        "#hashtag without a space",
        "    # indented four spaces (code)",
        "####### seven hashes",
        "#",  # an empty heading marker is not a section
    ],
)
def test_things_that_are_not_headings(line: str) -> None:
    assert sections(md(f"{line}\nmore\n")) == [((), f"{line}\nmore")]


def test_up_to_three_leading_spaces_still_make_a_heading() -> None:
    assert sections(md("   ## Indented\nbody\n")) == [(("Indented",), "Indented\nbody")]


def test_setext_headings() -> None:
    text = "Guide\n=====\nWelcome.\n\nSetup\n-----\nInstall it.\n"
    assert sections(md(text)) == [
        (("Guide",), "Guide\nWelcome."),
        (("Guide", "Setup"), "Setup\nInstall it."),
    ]


def test_a_thematic_break_after_a_blank_line_is_not_a_heading() -> None:
    text = "Paragraph one.\n\n---\n\nParagraph two.\n"
    assert sections(md(text)) == [((), "Paragraph one.\n\n---\n\nParagraph two.")]


# --- code blocks ----------------------------------------------------------------------------


def test_code_blocks_are_kept_intact_and_hold_no_headings() -> None:
    text = "# Usage\nRun:\n```python\n# not a heading: a comment\n\nTitle\n=====\n```\nDone.\n"
    document = md(text)
    assert sections(document) == [
        (
            ("Usage",),
            "Usage\nRun:\n```python\n# not a heading: a comment\n\nTitle\n=====\n```\nDone.",
        )
    ]
    assert document.stats == {"headings": 1, "code_blocks": 1}


def test_a_fence_closes_only_with_the_same_character_and_length() -> None:
    # Each would-be closer is followed by a "#" line: if the fence closed too early, that
    # line would become a heading and the test would see it.
    text = (
        "````\n"
        "```\n"  # shorter: does not close
        "# still code A\n"
        "~~~~\n"  # other character: does not close
        "# still code B\n"
        "```` not a close (info string)\n"
        "# still code C\n"
        "````\n"  # closes
        "# Real heading\n"
        "after\n"
    )
    blocks = sections(md(text))
    assert len(blocks) == 2
    assert blocks[0][0] == ()
    for line in ("# still code A", "# still code B", "# still code C"):
        assert line in blocks[0][1]
    assert blocks[1] == (("Real heading",), "Real heading\nafter")


def test_an_unclosed_fence_keeps_the_rest_as_code() -> None:
    text = "Before\n~~~\n# inside\n## also inside\n"
    assert sections(md(text)) == [((), "Before\n~~~\n# inside\n## also inside")]
