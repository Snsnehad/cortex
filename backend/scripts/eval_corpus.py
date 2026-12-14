"""Build the retrieval evaluation corpus (TASK-14.01) from ``eval/manifest.json``.

    uv run python -m scripts.eval_corpus            # fetch what is missing, build, verify
    uv run python -m scripts.eval_corpus --offline  # build and verify from sources already here
    uv run python -m scripts.eval_corpus --record   # write new hashes and page counts

The corpus is not committed: the manifest pins every source by URL and SHA-256, and the build
is byte-for-byte reproducible, so the same command gives the same files on any machine. Sources
go to ``eval/corpus/sources/``, documents to ``eval/corpus/`` (both ignored by git).

Three builds:

* ``copy``: the source as it is (the PDFs).
* ``rst-docx``: a Python PEP (reStructuredText) turned into a Word document whose section titles
  are Word headings, so the DOCX parser sees the same sections.
* ``markdown``: several Markdown pages joined into one file under one title, each page's
  headings one level down, relative links reduced to their text, and the licence notice the
  source asks for at the end.
"""

import argparse
import hashlib
import io
import json
import re
import sys
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import httpx
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "eval" / "manifest.json"
CORPUS = ROOT / "eval" / "corpus"
MAX_SOURCE_BYTES = 25 * 1024 * 1024
# Zip entries carry a timestamp; a fixed one keeps the DOCX bytes the same on every build.
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)


class CorpusError(Exception):
    """A source or a built document does not match the manifest."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- reStructuredText (a PEP) → Word ------------------------------------------------------------

_UNDERLINE = re.compile(r"^([=\-~^\"'`#*+:.])\1{2,}\s*$")
_ROLE_WITH_TARGET = re.compile(r":[a-z]+:`([^`<]+?)\s*<[^>]+>`")
_PEP_ROLE = re.compile(r":pep:`(\d+)`")
_ROLE = re.compile(r":[a-z]+:`([^`]+)`")
_LINK = re.compile(r"`([^`<]+?)\s*<[^>]+>`__?")
_REF = re.compile(r"`([^`]+)`_")
_LITERAL = re.compile(r"``(.+?)``")
_OPTION = re.compile(r"^\s+:[\w-]+:(\s|$)")
_FOOTNOTE_REF = re.compile(r"\s*\[#[\w-]*\]_")


def rst_inline(text: str) -> str:
    """Inline markup to plain text: links and roles keep their words, literals lose quotes."""
    text = _ROLE_WITH_TARGET.sub(r"\1", text)
    text = _PEP_ROLE.sub(r"PEP \1", text)
    text = _ROLE.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    text = _REF.sub(r"\1", text)
    text = _LITERAL.sub(r"\1", text)
    return _FOOTNOTE_REF.sub("", text)


@dataclass(frozen=True)
class Paragraph:
    text: str
    level: int | None = None  # heading level, 1 = the title
    code: bool = False  # kept line by line


def _is_title(lines: list[str], i: int) -> bool:
    if i + 1 >= len(lines) or not lines[i].strip() or lines[i].startswith(" "):
        return False
    underline = _UNDERLINE.match(lines[i + 1])
    return bool(underline) and len(lines[i + 1].rstrip()) >= len(lines[i].rstrip())


def parse_rst(source: str) -> tuple[dict[str, str], list[Paragraph]]:
    """A PEP's header fields and its body as headings and paragraphs (levels from 2)."""
    lines = source.replace("\r\n", "\n").split("\n")
    header: dict[str, str] = {}
    i = 0
    while i < len(lines) and lines[i].strip():
        if not lines[i].startswith((" ", "\t")) and ":" in lines[i]:
            key, _, value = lines[i].partition(":")
            header[key.strip()] = value.strip()
        i += 1
    levels: list[str] = []
    out: list[Paragraph] = []
    block: list[str] = []
    code_next: int | None = None  # a literal block follows, indented beyond this

    def flush() -> None:
        nonlocal code_next
        if not block:
            return
        text = " ".join(line.strip() for line in block if line.strip())
        if text.endswith("::"):
            text = text[:-2].rstrip()
            text = text + ":" if text and text[-1] not in ":." else text
            code_next = _indent(block[0])
        if text:
            out.append(Paragraph(rst_inline(text)))
        block.clear()

    while i < len(lines):
        line = lines[i]
        if _is_title(lines, i):
            flush()
            code_next = None
            mark = lines[i + 1].strip()[0]
            if mark not in levels:
                levels.append(mark)
            out.append(Paragraph(rst_inline(line.strip()), level=levels.index(mark) + 2))
            i += 2
            continue
        if line.lstrip().startswith(".. ") and not block:
            directive = line.lstrip()[3:].strip()
            if directive.startswith("code-block::"):
                code_next = _indent(line)
            elif directive.startswith("rubric::"):
                out.append(Paragraph(directive.removeprefix("rubric::").strip()))
            elif directive.startswith("[") and "]" in directive:
                block.append(directive.split("]", 1)[1])
            i += 1
            continue
        if code_next is not None and not block and line.strip() and _indent(line) > code_next:
            i = _literal_block(lines, i, code_next, out)
            code_next = None
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        if block and _is_new_item(line):
            flush()
        block.append(line)
        i += 1
    flush()
    return header, out


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _literal_block(lines: list[str], start: int, base: int, out: list[Paragraph]) -> int:
    """An indented literal block (after ``::`` or ``.. code-block::``): its lines as they are,
    without the directive's option lines (``:class: good``). Returns where it ends."""
    end = start
    while end < len(lines) and (not lines[end].strip() or _indent(lines[end]) > base):
        end += 1
    body = [line for line in lines[start:end] if not _OPTION.match(line)]
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    if body:
        out.append(Paragraph("\n".join(_dedent(body)), code=True))
    return end


def _is_new_item(line: str) -> bool:
    return bool(re.match(r"^\s*([-*+]|\d+\.|#\.)\s", line))


def _dedent(lines: list[str]) -> list[str]:
    widths = [len(line) - len(line.lstrip()) for line in lines if line.strip()]
    cut = min(widths, default=0)
    return [line[cut:].rstrip() for line in lines]


_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/'
    'vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/'
    'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/'
    'vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    "</Types>"
)
_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/officeDocument" Target="word/document.xml"/></Relationships>'
)
_DOCUMENT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/styles" Target="styles.xml"/></Relationships>'
)


def _styles() -> str:
    headings = "".join(
        f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/>'
        f'<w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:outlineLvl w:val="{n - 1}"/></w:pPr>'
        f'<w:rPr><w:b/><w:sz w:val="{36 - 4 * n}"/></w:rPr></w:style>'
        for n in range(1, 5)
    )
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="{_W_NS}">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
        "</w:style>"
        '<w:style w:type="paragraph" w:styleId="Code"><w:name w:val="Code"/>'
        '<w:basedOn w:val="Normal"/><w:rPr><w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>'
        f"</w:rPr></w:style>{headings}</w:styles>"
    )


def _run(text: str) -> str:
    return f'<w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def _paragraph_xml(paragraph: Paragraph) -> str:
    if paragraph.level is not None:
        style = f"Heading{min(paragraph.level, 4)}"
        return f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>{_run(paragraph.text)}</w:p>'
    if paragraph.code:
        runs = "<w:r><w:br/></w:r>".join(_run(line) for line in paragraph.text.split("\n"))
        return f'<w:p><w:pPr><w:pStyle w:val="Code"/></w:pPr>{runs}</w:p>'
    return f"<w:p>{_run(paragraph.text)}</w:p>"


def make_docx(paragraphs: Sequence[Paragraph]) -> bytes:
    body = "".join(_paragraph_xml(p) for p in paragraphs)
    document = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{_W_NS}">'
        f"<w:body>{body}</w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in (
            ("[Content_Types].xml", _CONTENT_TYPES),
            ("_rels/.rels", _RELS),
            ("word/_rels/document.xml.rels", _DOCUMENT_RELS),
            ("word/document.xml", document),
            ("word/styles.xml", _styles()),
        ):
            info = zipfile.ZipInfo(name, date_time=_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, content)
    return buffer.getvalue()


def rst_to_docx(source: str, *, notice: str) -> bytes:
    header, body = parse_rst(source)
    title = (
        f"PEP {header['PEP']} \N{EN DASH} {header['Title']}"
        if "PEP" in header
        else header.get("Title")
    )
    paragraphs = [Paragraph(title or "Untitled", level=1), Paragraph(notice), *body]
    return make_docx(paragraphs)


# --- Markdown pages → one Markdown file ---------------------------------------------------------

_SETEXT = re.compile(r"^(?P<title>[^\n]+)\n(?P<mark>=+|-+)[ \t]*$", re.MULTILINE)
_ATX_HEADING = re.compile(r"^(#{1,6})(?=[ \t])", re.MULTILINE)
_ANCHOR = re.compile(r"[ \t]*\{#[\w-]+\}[ \t]*$", re.MULTILINE)
_RELATIVE_LINK = re.compile(r"\[([^\]]+)\]\((?!https?:|mailto:)[^)]*\)")
_FENCE = re.compile(r"^(```|~~~)", re.MULTILINE)


def _top_level_two(page: str) -> str:
    """Setext headings become ATX, ``{#anchor}`` ids go, and the page's highest heading lands
    on level 2 (under the file's one title), the others keeping their distance below it.
    Lines inside code fences are left alone."""
    parts = _FENCE.split(page)
    prose = [i for i, part in enumerate(parts) if _outside_fence(parts, i)]
    for i in prose:
        parts[i] = _SETEXT.sub(
            lambda m: ("# " if m["mark"][0] == "=" else "## ") + m["title"].strip(), parts[i]
        )
        parts[i] = _ANCHOR.sub("", parts[i])
    levels = [len(m[1]) for i in prose for m in _ATX_HEADING.finditer(parts[i])]
    shift = 2 - min(levels, default=2)
    for i in prose:
        parts[i] = _ATX_HEADING.sub(lambda m: "#" * min(6, len(m[1]) + shift), parts[i])
    return "".join(parts)


def _outside_fence(parts: list[str], index: int) -> bool:
    return sum(1 for part in parts[:index] if part in ("```", "~~~")) % 2 == 0


def join_markdown(title: str, pages: Sequence[str], *, notice: str) -> bytes:
    body = "\n\n".join(_RELATIVE_LINK.sub(r"\1", _top_level_two(page)).strip() for page in pages)
    text = f"# {title}\n\n{body}\n\n---\n\n{notice.strip()}\n"
    return text.encode("utf-8")


# --- manifest, fetching, verifying --------------------------------------------------------------


@dataclass(frozen=True)
class Built:
    document: dict[str, Any]
    data: bytes
    pages: int | None


def load_manifest(path: Path = MANIFEST) -> dict[str, Any]:
    manifest: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return manifest


def fetch_source(source: dict[str, Any], folder: Path, client: httpx.Client) -> Path:
    path: Path = folder / str(source["file"])
    if path.exists():
        return path
    url = str(source["url"])
    if not url.startswith("https://"):
        raise CorpusError(f"{source['file']}: only https sources are fetched")
    with client.stream("GET", url) as response:
        response.raise_for_status()
        data = bytearray()
        for piece in response.iter_bytes():
            data.extend(piece)
            if len(data) > MAX_SOURCE_BYTES:
                raise CorpusError(f"{source['file']}: larger than {MAX_SOURCE_BYTES} bytes")
    folder.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(data))
    return path


def build(document: dict[str, Any], folder: Path, *, record: bool = False) -> Built:
    sources: list[bytes] = []
    for source in document["sources"]:
        data = (folder / source["file"]).read_bytes()
        if record:
            source["sha256"] = sha256(data)
        elif sha256(data) != source["sha256"]:
            raise CorpusError(f"{source['file']}: the downloaded file is not the pinned one")
        sources.append(data)
    kind = document["build"]
    if kind == "copy":
        (data,) = sources
    elif kind == "rst-docx":
        (rst,) = sources
        data = rst_to_docx(rst.decode("utf-8"), notice=document["notice"])
    elif kind == "markdown":
        texts = [s.decode("utf-8") for s in sources]
        data = join_markdown(document["title"], texts, notice=document["notice"])
    else:
        raise CorpusError(f"{document['id']}: unknown build {kind!r}")
    pages = len(PdfReader(io.BytesIO(data)).pages) if document["format"] == "pdf" else None
    return Built(document, data, pages)


def run(
    *, offline: bool, record: bool, manifest_path: Path = MANIFEST, corpus: Path = CORPUS
) -> list[Built]:
    manifest = load_manifest(manifest_path)
    folder = corpus / "sources"
    if not offline:
        with httpx.Client(follow_redirects=True, timeout=60) as client:
            for document in manifest["documents"]:
                for source in document["sources"]:
                    fetch_source(source, folder, client)
    results: list[Built] = []
    for document in manifest["documents"]:
        built = build(document, folder, record=record)
        if record:
            document["sha256"] = sha256(built.data)
            document["bytes"] = len(built.data)
            document["pages"] = built.pages
        elif sha256(built.data) != document["sha256"]:
            raise CorpusError(f"{document['file']}: built file differs from the manifest")
        elif built.pages != document["pages"]:
            raise CorpusError(f"{document['file']}: {built.pages} pages, not {document['pages']}")
        (corpus / document["file"]).write_bytes(built.data)
        results.append(built)
    if record:
        text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
        manifest_path.write_text(text, encoding="utf-8", newline="\n")
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--offline", action="store_true", help="never download")
    parser.add_argument("--record", action="store_true", help="write hashes into the manifest")
    args = parser.parse_args(argv)
    try:
        results = run(offline=args.offline, record=args.record)
    except (CorpusError, FileNotFoundError, httpx.HTTPError) as error:
        print(f"Corpus not built: {error}", file=sys.stderr)
        return 1
    pages = sum(r.pages or 0 for r in results)
    for r in results:
        size = f"{r.pages} pages" if r.pages else f"{len(r.data) // 1024} KB"
        print(f"  {r.document['file']} ({size})")
    print(f"{len(results)} documents, {pages} PDF pages, in {CORPUS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
