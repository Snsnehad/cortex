"""The evaluation corpus (TASK-14.01): its manifest, and the builds that make it reproducible."""

import io
import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.rag.ingestion.pipeline import extract
from app.uploads.detect import DOCX_MIME, MARKDOWN_MIME, detect_file_type
from scripts import eval_corpus
from scripts.eval_corpus import (
    MANIFEST,
    CorpusError,
    Paragraph,
    fetch_source,
    join_markdown,
    make_docx,
    parse_rst,
    rst_inline,
    rst_to_docx,
    run,
    sha256,
)

HEX64 = re.compile(r"^[0-9a-f]{64}$")


def headings_and_text(data: bytes, mime: str) -> list[tuple[tuple[str, ...], str]]:
    blocks = extract(io.BytesIO(data), mime).document.blocks
    return [(block.heading_path, block.text) for block in blocks]


# --- the committed manifest ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def documents() -> list[dict[str, Any]]:
    manifest: dict[str, Any] = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return list(manifest["documents"])


def test_the_corpus_meets_the_plan(documents: list[dict[str, Any]]) -> None:
    """At least 8 documents, at least 200 pages, PDF, DOCX and Markdown."""
    assert len(documents) >= 8
    assert sum(d["pages"] for d in documents if d["format"] == "pdf") >= 200
    assert {d["format"] for d in documents} == {"pdf", "docx", "md"}
    assert len({d["id"] for d in documents}) == len(documents)
    assert len({d["file"].lower() for d in documents}) == len(documents)


def test_every_document_records_its_licence_and_pinned_sources(
    documents: list[dict[str, Any]],
) -> None:
    for document in documents:
        assert document["licence"].strip(), document["id"]
        assert document["licence_url"].startswith("https://"), document["id"]
        assert HEX64.match(document["sha256"]), document["id"]
        assert document["bytes"] > 0
        assert (document["pages"] or 0) > 0 if document["format"] == "pdf" else True
        assert document["sources"]
        for source in document["sources"]:
            assert source["url"].startswith("https://"), source["file"]
            assert HEX64.match(source["sha256"]), source["file"]
            # A branch name would move; git sources are pinned to a commit.
            if "githubusercontent.com" in source["url"]:
                assert re.search(r"/[0-9a-f]{40}/", source["url"]), source["url"]


def test_licences_that_ask_for_attribution_carry_it(documents: list[dict[str, Any]]) -> None:
    for document in documents:
        if document["licence"] == "CC BY 3.0":
            assert "CC BY 3.0" in document["notice"]
            assert "Changes:" in document["notice"]  # CC BY: indicate if changes were made
        if document["licence"] == "MIT":
            assert "Permission is hereby granted" in document["notice"]
            assert "Copyright (c)" in document["notice"]


# --- reStructuredText → Word ---------------------------------------------------------------------

PEP = """PEP: 9999
Title: A Small Test
Author: Someone <someone@example.com>

Introduction
============

This refers to :pep:`8`, to :pep:`the C style guide <7>`, to
`a site <https://example.com>`_ and to ``len()``.[#fn]_

Section Two
===========

A sub part
----------

Look at this::

    x = 1

    y = 2

Back to prose.

- An item with code:

  .. code-block::
     :class: good

     import os

  The item goes on.

- Another item.

.. rubric:: Footnotes

.. [#fn] The footnote text.

.. _a target: https://example.com
"""


def test_section_titles_become_word_headings_the_parser_reads() -> None:
    data = rst_to_docx(PEP, notice="Public domain.")
    sections = headings_and_text(data, DOCX_MIME)

    paths = [path for path, _ in sections]
    title = "PEP 9999 \N{EN DASH} A Small Test"
    assert (title, "Introduction") in paths
    assert (title, "Section Two") in paths
    assert (title, "Section Two", "A sub part") in paths
    assert "Public domain." in sections[0][1]


def test_inline_markup_becomes_plain_text() -> None:
    assert rst_inline(":pep:`8`") == "PEP 8"
    assert rst_inline(":pep:`the C guide <7>`") == "the C guide"
    assert rst_inline("`a site <https://example.com>`_") == "a site"
    assert rst_inline("`a site <https://example.com>`__") == "a site"
    assert rst_inline("see `Footnotes`_") == "see Footnotes"
    assert rst_inline("``len()``") == "len()"
    assert rst_inline("done.[#fn]_") == "done."
    assert rst_inline(":ref:`Naming`") == "Naming"


def test_literal_blocks_keep_their_lines_and_lose_directive_options() -> None:
    header, body = parse_rst(PEP)

    assert header["Title"] == "A Small Test"
    code = [p.text for p in body if p.code]
    assert code == ["x = 1\n\ny = 2", "import os"]
    prose = [p.text for p in body if not p.code and p.level is None]
    assert "Look at this:" in prose  # "::" → ":"
    assert "The item goes on." in prose
    assert "Back to prose." in prose
    assert "Footnotes" in prose
    assert "The footnote text." in prose
    assert not [p for p in prose if ":class:" in p or ".. " in p or "https://" in p]


def test_word_output_is_a_real_docx_and_the_same_bytes_every_time() -> None:
    paragraphs = [
        Paragraph("Title", level=1),
        Paragraph("Body & <text>"),
        Paragraph("a\nb", code=True),
    ]

    first, second = make_docx(paragraphs), make_docx(paragraphs)

    assert first == second
    assert detect_file_type(io.BytesIO(first), "x.docx").mime_type == DOCX_MIME
    ((path, text),) = headings_and_text(first, DOCX_MIME)
    assert path == ("Title",)
    assert "Body & <text>" in text
    assert "a\nb" in text


# --- Markdown pages → one file -------------------------------------------------------------------

PAGE_SETEXT = """Introduction
============

See [the next page](./codebase) and [Git](https://git-scm.com/).
"""
PAGE_ATX = """## I. Codebase {#codebase}
### One codebase

```
# not a heading
```
"""


def test_markdown_pages_sit_side_by_side_under_one_title() -> None:
    data = join_markdown("The App", [PAGE_SETEXT, PAGE_ATX], notice="MIT notice here.")
    text = data.decode("utf-8")

    assert detect_file_type(io.BytesIO(data), "x.md").mime_type == MARKDOWN_MIME
    paths = [path for path, _ in headings_and_text(data, MARKDOWN_MIME)]
    assert ("The App", "Introduction") in paths
    assert ("The App", "I. Codebase") in paths  # beside Introduction, not under it
    assert ("The App", "I. Codebase", "One codebase") in paths
    assert "{#" not in text
    assert "See the next page and [Git](https://git-scm.com/)." in text
    assert "```\n# not a heading\n```" in text
    assert text.rstrip().endswith("MIT notice here.")


# --- fetching, building, verifying ---------------------------------------------------------------


def small_manifest(tmp_path: Path) -> Path:
    sources = tmp_path / "corpus" / "sources"
    sources.mkdir(parents=True)
    (sources / "pep.rst").write_text(PEP, encoding="utf-8", newline="\n")
    (sources / "a.md").write_text(PAGE_SETEXT, encoding="utf-8", newline="\n")
    (sources / "b.md").write_text(PAGE_ATX, encoding="utf-8", newline="\n")
    manifest = {
        "documents": [
            {
                "id": "pep",
                "file": "pep.docx",
                "format": "docx",
                "build": "rst-docx",
                "licence": "Public domain",
                "notice": "Public domain.",
                "sources": [
                    {"file": "pep.rst", "url": "https://example.com/pep.rst", "sha256": ""}
                ],
            },
            {
                "id": "app",
                "file": "app.md",
                "format": "md",
                "title": "The App",
                "build": "markdown",
                "licence": "MIT",
                "notice": "MIT.",
                "sources": [
                    {"file": "a.md", "url": "https://example.com/a.md", "sha256": ""},
                    {"file": "b.md", "url": "https://example.com/b.md", "sha256": ""},
                ],
            },
        ]
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def test_record_then_verify_rebuilds_the_same_files(tmp_path: Path) -> None:
    manifest = small_manifest(tmp_path)
    corpus = tmp_path / "corpus"

    recorded = run(offline=True, record=True, manifest_path=manifest, corpus=corpus)
    first = (corpus / "pep.docx").read_bytes()
    (corpus / "pep.docx").unlink()
    verified = run(offline=True, record=False, manifest_path=manifest, corpus=corpus)

    saved = json.loads(manifest.read_text(encoding="utf-8"))["documents"]
    assert [d["sha256"] for d in saved] == [sha256(b.data) for b in recorded]
    assert saved[0]["sources"][0]["sha256"] == sha256(PEP.encode())
    assert [b.data for b in verified] == [b.data for b in recorded]
    assert (corpus / "pep.docx").read_bytes() == first


def test_a_source_that_changed_upstream_is_refused(tmp_path: Path) -> None:
    manifest = small_manifest(tmp_path)
    corpus = tmp_path / "corpus"
    run(offline=True, record=True, manifest_path=manifest, corpus=corpus)
    (corpus / "sources" / "b.md").write_text(
        PAGE_ATX + "\nNew upstream text.\n", encoding="utf-8", newline="\n"
    )

    with pytest.raises(CorpusError, match=r"b\.md: the downloaded file is not the pinned one"):
        run(offline=True, record=False, manifest_path=manifest, corpus=corpus)


def test_a_build_that_no_longer_matches_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = small_manifest(tmp_path)
    corpus = tmp_path / "corpus"
    run(offline=True, record=True, manifest_path=manifest, corpus=corpus)
    monkeypatch.setattr(eval_corpus, "join_markdown", lambda *a, **k: b"# changed\n")

    with pytest.raises(CorpusError, match=r"app\.md: built file differs"):
        run(offline=True, record=False, manifest_path=manifest, corpus=corpus)


def test_a_wrong_page_count_is_refused(tmp_path: Path) -> None:
    manifest_path = small_manifest(tmp_path)
    corpus = tmp_path / "corpus"
    run(offline=True, record=True, manifest_path=manifest_path, corpus=corpus)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["documents"][0]["pages"] = 3
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(CorpusError, match="None pages, not 3"):
        run(offline=True, record=False, manifest_path=manifest_path, corpus=corpus)


def client_serving(body: bytes, seen: list[str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_downloads_only_what_is_missing(tmp_path: Path) -> None:
    seen: list[str] = []
    source = {"file": "x.pdf", "url": "https://example.com/x.pdf"}
    with client_serving(b"%PDF-1.7 bytes", seen) as client:
        first = fetch_source(source, tmp_path / "sources", client)
        again = fetch_source(source, tmp_path / "sources", client)

    assert first == again
    assert first.read_bytes() == b"%PDF-1.7 bytes"
    assert seen == ["https://example.com/x.pdf"]


def test_fetch_refuses_plain_http_and_oversized_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(eval_corpus, "MAX_SOURCE_BYTES", 10)
    with client_serving(b"x" * 11, seen) as client:
        with pytest.raises(CorpusError, match="only https"):
            fetch_source({"file": "a", "url": "http://example.com/a"}, tmp_path, client)
        with pytest.raises(CorpusError, match="larger than 10 bytes"):
            fetch_source({"file": "b", "url": "https://example.com/b"}, tmp_path, client)

    assert seen == ["https://example.com/b"]
    assert not (tmp_path / "b").exists()


# --- the real corpus, where it has been built ----------------------------------------------------


@pytest.mark.eval
@pytest.mark.skipif(
    not (eval_corpus.CORPUS / "sources").is_dir(),
    reason="corpus sources not fetched (uv run python -m scripts.eval_corpus)",
)
def test_the_fetched_sources_build_the_pinned_corpus() -> None:
    built = run(offline=True, record=False)

    assert len(built) == len(json.loads(MANIFEST.read_text(encoding="utf-8"))["documents"])
