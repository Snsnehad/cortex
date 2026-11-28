"""Text cleaning and the offset map back to the original (TASK-06.04)."""

import random
import sys
import unicodedata

import pytest

from app.rag.ingestion import clean as clean_module
from app.rag.ingestion.clean import CleanedBlock, clean_document
from app.rag.ingestion.parsed import ExtractionError, ParsedDocument, TextBlock


def clean(text: str) -> CleanedBlock:
    return clean_document(ParsedDocument(blocks=[TextBlock(text)])).blocks[0]


def cleaned(text: str) -> str:
    return clean(text).text


# --- characters -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a\r\nb\rc\fd\ve", "a\nb\nc\nd\ne"),
        ("line\u2028next\u2029para", "line\nnext\npara"),
        ("nul\x00here", "nulhere"),
        ("zero\u200bwidth\u200djoin", "zerowidthjoin"),
        ("soft\u00adhyphen", "softhyphen"),
        ("\ufeffbom start", "bom start"),
        ("rtl\u202emark\u202c", "rtlmark"),
    ],
)
def test_line_endings_and_invisible_characters(raw: str, expected: str) -> None:
    assert cleaned(raw) == expected


def test_the_invisible_set_matches_a_full_unicode_scan() -> None:
    """The fast scan covers only planes 0, 1 and 14; prove nothing is missed elsewhere."""
    everywhere = {
        chr(c)
        for c in range(sys.maxunicode + 1)
        if unicodedata.category(chr(c)) in ("Cc", "Cf") and chr(c) not in "\t\n"
    }
    fast = set(clean_module._INVISIBLE.findall("".join(sorted(everywhere))))
    assert fast == everywhere


# --- NFKC -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ﬁnancial ﬂow", "financial flow"),
        ("\uff21\uff22\uff23 \uff11\uff12\uff13", "ABC 123"),
        ("no\u00a0break", "no break"),
        ("cafe\u0301", "café"),  # combining accent composes
    ],
)
def test_compatibility_forms_become_plain(raw: str, expected: str) -> None:
    assert cleaned(raw) == expected


# --- de-hyphenation -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("infor-\nmation is key", "information is key"),
        ("infor-\n   mation", "information"),  # indentation after the break
        ("Jean-\nPierre came", "Jean-\nPierre came"),  # capital: a name, keep
        ("2020-\n2021 budget", "2020-\n2021 budget"),  # numbers, keep
        ("Model 3-\nseries car", "Model 3-\nseries car"),  # digit before the hyphen, keep
        ("well-known fact", "well-known fact"),  # no line break, untouched
        ("Items:\n- first\n- second", "Items:\n- first\n- second"),  # list dashes
        ("Ende-\nüberall", "Endeüberall"),  # non-ASCII lowercase letters too
    ],
)
def test_words_broken_at_line_ends_are_rejoined(raw: str, expected: str) -> None:
    assert cleaned(raw) == expected


# --- whitespace -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a   b\t\tc   ", "a b c"),
        ("one\n\n\n\n\ntwo", "one\n\ntwo"),
        ("\n\n  \n\nstart\n\nend\n\n\n", "start\n\nend"),
        ("Plan:\n  - nested item\n    - deeper", "Plan:\n  - nested item\n    - deeper"),
        ("col1\tcol2", "col1 col2"),
    ],
)
def test_whitespace(raw: str, expected: str) -> None:
    assert cleaned(raw) == expected


def test_code_blocks_are_left_exactly_as_written() -> None:
    code = "```\ndef f():\n    return  x   # spaced\n\n\n\nﬁ = infor-\nmation\n```"
    raw = f"Before   text\n{code}\nAfter   text"
    assert cleaned(raw) == f"Before text\n{code}\nAfter text"


# --- headers and footers --------------------------------------------------------------------


def pdf(*pages: str) -> ParsedDocument:
    return ParsedDocument(
        blocks=[TextBlock(text, page=i + 1) for i, text in enumerate(pages)],
        page_count=len(pages),
    )


NL = chr(10)
WORDS = [
    "alpha",
    "bravo",
    "charlie",
    "delta",
    "echo",
    "foxtrot",
    "golf",
    "hotel",
    "india",
    "juliet",
    "kilo",
    "lima",
]


def body(page: int, lines: int = 10) -> list[str]:
    """Varied body lines, as on a real page (not lines that differ only in their digits)."""
    rng = random.Random(page)
    return [" ".join(rng.sample(WORDS, 6)) + "." for _ in range(lines)]


def test_repeated_headers_and_page_footers_are_removed() -> None:
    pages = [
        NL.join(["ACME Corp - Confidential", "Chapter 2: Benefits", *body(n), f"Page {n} of 5"])
        for n in range(1, 6)
    ]
    document = clean_document(pdf(*pages))

    for n, block in enumerate(document.blocks, start=1):
        assert block.text == NL.join(body(n))  # header, running title and footer gone
    assert document.stats["header_footer_lines_removed"] == 15


def test_a_line_on_too_few_pages_is_kept() -> None:
    pages = ["Draft\nBody one", "Draft\nBody two", "Body three", "Body four", "Body five"]
    document = clean_document(pdf(*pages))
    assert document.blocks[0].text == "Draft\nBody one"  # 2 of 5 pages: below 60 %


def test_a_line_on_under_60_percent_of_pages_is_kept() -> None:
    """4 of 10 pages: the 3-page minimum is met, so the 60 % share alone must decide."""
    pages = [NL.join([*(["Draft copy"] if n < 4 else []), *body(n)]) for n in range(10)]
    document = clean_document(pdf(*pages))
    assert all(b.text.startswith("Draft copy") for b in document.blocks[:4])
    assert document.stats["header_footer_lines_removed"] == 0


def test_short_documents_are_not_touched() -> None:
    document = clean_document(pdf("Title\nOne", "Title\nTwo"))  # fewer than 3 pages
    assert [b.text for b in document.blocks] == ["Title\nOne", "Title\nTwo"]


def test_repeated_body_lines_in_the_middle_are_kept() -> None:
    pages = [
        NL.join([*body(n, 4), "Same sentence in the body.", *body(n + 10, 4)]) for n in range(5)
    ]
    document = clean_document(pdf(*pages))
    assert all("Same sentence in the body." in b.text for b in document.blocks)
    assert document.stats["header_footer_lines_removed"] == 0


def test_structured_formats_are_not_searched_for_headers() -> None:
    blocks = [TextBlock("Note\nbody", heading_path=("A",)) for _ in range(5)]
    document = clean_document(ParsedDocument(blocks=blocks))
    assert all(b.text == "Note\nbody" for b in document.blocks)


# --- emptiness and metadata -----------------------------------------------------------------


def test_blocks_that_clean_to_nothing_are_dropped() -> None:
    document = clean_document(
        ParsedDocument(blocks=[TextBlock("\u200b\x00 \n"), TextBlock("Real", page=2)])
    )
    assert [(b.text, b.page) for b in document.blocks] == [("Real", 2)]
    assert document.stats["blocks_emptied"] == 1


def test_a_document_that_cleans_to_nothing_is_empty() -> None:
    with pytest.raises(ExtractionError) as caught:
        clean_document(ParsedDocument(blocks=[TextBlock("\u200b\u200b")]))
    assert caught.value.code == "EXTRACTION_EMPTY"


def test_page_and_heading_path_are_kept() -> None:
    document = clean_document(ParsedDocument(blocks=[TextBlock("x", 7, ("A", "B"))]))
    assert (document.blocks[0].page, document.blocks[0].heading_path) == (7, ("A", "B"))


# --- the offset map -------------------------------------------------------------------------


def test_offsets_point_back_at_the_original_characters() -> None:
    raw = "\ufeffThe   ﬁrst  infor-\n  mation\r\nends."
    block = clean(raw)

    assert block.text == "The first information\nends."
    for i, char in enumerate(block.text):
        original = raw[block.offsets.to_original(i)]
        assert original == char or (char in "fi" and original == "ﬁ") or char in " \n"
    assert raw[block.offsets.to_original(block.text.index("mation"))] == "m"
    assert block.offsets.to_original(len(block.text)) == len(raw)


ALPHABET = [
    *list("abcdefgh ABC 0123 "),
    "\n",
    "\t",
    "\r",
    "-",
    "\x00",
    "\u200b",
    "ﬁ",
    "\xa0",
    "é",
    "e\u0301",
    "```",
]


@pytest.mark.parametrize("seed", range(400))
def test_offset_map_properties_on_random_text(seed: int) -> None:
    """For any input: every cleaned position maps inside the original, positions never go
    backwards, and visible characters map to themselves (or to the ligature they came from)."""
    rng = random.Random(seed)
    raw = "".join(rng.choice(ALPHABET) for _ in range(rng.randint(1, 120)))
    try:
        document = clean_document(ParsedDocument(blocks=[TextBlock(raw)]))
    except ExtractionError:
        return  # nothing visible left: nothing to map
    block = document.blocks[0]

    mapped = [block.offsets.to_original(i) for i in range(len(block.text))]
    assert all(0 <= m < len(raw) for m in mapped)
    assert mapped == sorted(mapped)
    for i, char in enumerate(block.text):
        if char.isalnum() and char.isascii():
            original = raw[mapped[i]]
            assert original == char or original == "ﬁ", (seed, i, char, original)
