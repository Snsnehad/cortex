"""Token counting and structure-aware chunking (TASK-06.05)."""

import hashlib
import itertools
import random
import uuid

import pytest

from app.models.document import chunk_id
from app.rag.chunking.chunker import Chunk, chunk_budget, chunk_document, document_text
from app.rag.chunking.tokens import ApproximateTokenCounter
from app.rag.ingestion.clean import CleanedDocument, clean_document
from app.rag.ingestion.parsed import ParsedDocument, TextBlock

COUNTER = ApproximateTokenCounter()
DOCUMENT_ID = uuid.UUID("01900000-0000-7000-8000-0000000000aa")
PROFILE = "bge-small-en-v1.5__384__v1"
NL = chr(10)


class WordCounter:
    """One token per whitespace-separated word: makes sizes easy to reason about."""

    def count(self, text: str) -> int:
        return len(text.split())


def cleaned(*blocks: TextBlock) -> CleanedDocument:
    return clean_document(ParsedDocument(blocks=list(blocks)))


def chunk(
    document: CleanedDocument, size: int = 50, overlap: int = 0, counter: object = None
) -> list[Chunk]:
    return chunk_document(
        document,
        document_id=DOCUMENT_ID,
        embedding_profile=PROFILE,
        chunk_size_tokens=size,
        chunk_overlap_tokens=overlap,
        max_input_tokens=512,
        counter=counter or WordCounter(),  # type: ignore[arg-type]
    )


def sentences(prefix: str, n: int, words: int = 5) -> str:
    return " ".join(f"{prefix}{i} " + " ".join(["w"] * (words - 1)) + "." for i in range(n))


# --- the approximate counter ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "minimum"),
    [
        ("", 0),
        ("fox", 1),
        ("The quick brown fox.", 5),  # BERT: the, quick, brown, fox, "."
        ("internationalization", 2),  # long words split into word pieces
        ("2026-11-28", 5),  # 2026 - 11 - 28
        ("Hello, world!", 4),
        ("日本語", 3),  # one token per CJK character
    ],
)
def test_the_approximation_never_counts_fewer_than_the_real_pieces(text: str, minimum: int) -> None:
    assert COUNTER.count(text) >= minimum


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026", 2),  # digits: one token per three
        ("123456789", 3),
        ("a", 1),
        ("data", 1),  # up to four letters: one token
        ("information", 3),  # 1 + one per four letters beyond four
        ("x_y", 3),
        ("日本", 2),
    ],
)
def test_the_approximation_rules(text: str, expected: int) -> None:
    assert COUNTER.count(text) == expected


def test_the_approximation_is_not_wildly_high_for_plain_english() -> None:
    text = "Employees receive twenty five days of paid vacation per calendar year."
    assert COUNTER.count(text) <= 2 * len(text.split()) + 1


def test_the_budget_leaves_room_for_the_models_special_tokens() -> None:
    assert chunk_budget(512, 512) == 510
    assert chunk_budget(256, 512) == 256


# --- basics ---------------------------------------------------------------------------------


def test_a_small_document_is_one_chunk_with_its_metadata() -> None:
    document = cleaned(TextBlock("Short text.", page=3, heading_path=("Benefits", "Vacation")))

    [only] = chunk(document)

    assert only.text == "Short text."
    assert (only.index, only.id) == (0, chunk_id(DOCUMENT_ID, PROFILE, 0))
    assert (only.char_start, only.char_end) == (0, len("Short text."))
    assert (only.page_start, only.page_end) == (3, 3)
    assert only.section_path == "Benefits > Vacation"
    assert only.content_hash == hashlib.sha256(b"Short text.").hexdigest()
    assert only.token_count == 2


def test_chunks_are_slices_of_the_document_text() -> None:
    document = cleaned(TextBlock(sentences("a", 30)), TextBlock(sentences("b", 30)))
    text = document_text(document)
    for c in chunk(document, size=40, overlap=10):
        assert text[c.char_start : c.char_end] == c.text


# --- structure ------------------------------------------------------------------------------


def test_chunks_never_cross_into_another_section() -> None:
    document = cleaned(
        TextBlock(sentences("a", 6), heading_path=("A",)),
        TextBlock(sentences("b", 6), heading_path=("B",)),
    )
    for c in chunk(document, size=1000):
        assert ("a0" in c.text) != ("b0" in c.text)
    assert [c.section_path for c in chunk(document, size=1000)] == ["A", "B"]


def test_pdf_pages_flow_into_one_chunk_and_record_their_span() -> None:
    document = cleaned(
        TextBlock("End of page two runs", page=2), TextBlock("into page three.", page=3)
    )
    [only] = chunk(document, size=100)
    assert (only.page_start, only.page_end) == (2, 3)


def test_a_full_chunk_backs_off_to_a_paragraph_boundary() -> None:
    first = sentences("p", 6)  # 30 words
    second = sentences("q", 6)
    document = cleaned(TextBlock(first + NL + NL + second))

    chunks = chunk(document, size=40)

    assert chunks[0].text == first  # not first + the start of the second paragraph


def test_backing_off_is_skipped_when_it_would_leave_a_chunk_under_half_full() -> None:
    short = sentences("p", 2)  # 10 words: backing off to it would leave 10 of 40
    long = sentences("q", 12)
    chunks = chunk(cleaned(TextBlock(short + NL + NL + long)), size=40)
    assert chunks[0].text.startswith(short + NL + NL + "q0")


def test_chunks_are_cut_at_sentence_ends() -> None:
    document = cleaned(TextBlock(sentences("s", 12, words=7)))
    chunks = chunk(document, size=25, overlap=8)
    assert all(c.text.endswith(".") for c in chunks)
    assert all(c.text.startswith("s") for c in chunks)  # and start at a sentence
    assert chunks[0].token_count == 21  # three whole sentences, not 25 words


def test_a_long_sentence_becomes_word_windows_within_the_budget() -> None:
    document = cleaned(TextBlock(" ".join(f"word{i}" for i in range(95)) + "."))
    chunks = chunk(document, size=20)
    assert all(c.token_count <= 20 for c in chunks)
    assert len(chunks) == 5


def test_a_single_huge_word_is_cut_by_characters() -> None:
    document = cleaned(TextBlock("x" * 400))
    chunks = chunk(document, size=10, counter=COUNTER)
    assert all(c.token_count <= 10 for c in chunks)
    assert "".join(c.text for c in chunks) == "x" * 400


def test_a_code_block_that_fits_stays_whole_even_with_blank_lines() -> None:
    """Intro (5 words) + code (8) exceed 12: the code moves to its own chunk whole rather
    than being cut line by line to fill the first chunk."""
    code = NL.join(["```", "a", "", "", "b", "c", "d", "e", "f", "```"])
    document = cleaned(TextBlock(sentences("intro", 1) + NL + code))
    assert [c.text for c in chunk(document, size=12)] == [sentences("intro", 1), code]


def test_a_code_block_too_large_is_split_by_lines() -> None:
    lines = [f"line_{i} = {i}" for i in range(40)]
    code = "```" + NL + NL.join(lines) + NL + "```"
    chunks = chunk(cleaned(TextBlock(code)), size=20)
    assert len(chunks) > 1
    assert all(c.token_count <= 20 for c in chunks)
    for c in chunks:  # never cut inside a line
        assert all(part.startswith(("line_", "```")) for part in c.text.split(NL) if part)


# --- overlap --------------------------------------------------------------------------------


def test_overlap_repeats_whole_trailing_sentences() -> None:
    document = cleaned(TextBlock(sentences("s", 20)))  # 20 sentences of 5 words
    chunks = chunk(document, size=25, overlap=10)
    for previous, current in itertools.pairwise(chunks):
        assert current.char_start < previous.char_end  # they overlap
        shared = document_text(document)[current.char_start : previous.char_end]
        assert WordCounter().count(shared) <= 10
        assert shared.endswith(".")  # whole sentences


def test_no_overlap_when_it_is_zero() -> None:
    chunks = chunk(cleaned(TextBlock(sentences("s", 20))), size=25, overlap=0)
    for previous, current in itertools.pairwise(chunks):
        assert current.char_start >= previous.char_end


def test_section_paths_are_truncated_to_the_column_size() -> None:
    document = cleaned(TextBlock("x", heading_path=tuple("h" * 300 for _ in range(5))))
    assert len(chunk(document)[0].section_path or "") == 1000


# --- properties on random documents ---------------------------------------------------------

WORDS = ["alpha", "beta", "gamma", "delta", "internationalization", "x", "2026", "naïve", "data"]


def random_document(rng: random.Random) -> CleanedDocument:
    blocks = []
    for page in range(1, rng.randint(1, 4) + 1):
        paragraphs = []
        for _ in range(rng.randint(1, 4)):
            sentence_list = [
                " ".join(rng.choice(WORDS) for _ in range(rng.randint(1, 30))) + rng.choice(".!?")
                for _ in range(rng.randint(1, 6))
            ]
            paragraphs.append(" ".join(sentence_list))
        heading = (rng.choice(["Intro", "Body"]),) if rng.random() < 0.5 else ()
        blocks.append(TextBlock((NL + NL).join(paragraphs), page=page, heading_path=heading))
    return cleaned(*blocks)


@pytest.mark.parametrize("seed", range(300))
def test_chunking_properties(seed: int) -> None:
    rng = random.Random(seed)
    document = random_document(rng)
    size = rng.randint(8, 120)
    overlap = rng.randint(0, size // 2)
    text = document_text(document)

    chunks = chunk(document, size=size, overlap=overlap, counter=COUNTER)

    # Every chunk within the budget, and not empty.
    assert all(0 < c.token_count <= size for c in chunks)
    # Together the chunks cover every visible character of the document.
    covered = [False] * len(text)
    for c in chunks:
        covered[c.char_start : c.char_end] = [True] * (c.char_end - c.char_start)
    assert all(covered[i] for i, ch in enumerate(text) if not ch.isspace())
    # In order, numbered 0..n-1, each a slice of the text.
    assert [c.index for c in chunks] == list(range(len(chunks)))
    assert [c.char_start for c in chunks] == sorted(c.char_start for c in chunks)
    assert all(text[c.char_start : c.char_end] == c.text for c in chunks)
    # Same input, same chunks (ids included).
    assert chunk(document, size=size, overlap=overlap, counter=COUNTER) == chunks
