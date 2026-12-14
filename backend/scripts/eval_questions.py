"""Check the evaluation question set (TASK-14.02) against the built corpus.

    uv run python -m scripts.eval_questions

Every gold label quotes evidence; this looks each phrase up on its page or section in the text
Cortex itself extracts from the corpus files (build them first: ``scripts.eval_corpus``).
Prints the questions by type and every phrase not found; exits 1 if any is missing.
"""

import io
import json
import sys
from collections import Counter
from pathlib import Path

from app.rag.evaluation.questions import DocumentText, load_questions, missing_evidence
from app.rag.ingestion.pipeline import extract
from app.uploads.detect import detect_file_type
from scripts.eval_corpus import CORPUS, MANIFEST

QUESTIONS = MANIFEST.parent / "questions.jsonl"


def corpus_text(manifest: Path = MANIFEST, corpus: Path = CORPUS) -> dict[str, DocumentText]:
    """Each document's extracted text, keyed by page or by section path below the title."""
    documents = json.loads(manifest.read_text(encoding="utf-8"))["documents"]
    texts: dict[str, DocumentText] = {}
    for document in documents:
        data = (corpus / document["file"]).read_bytes()
        mime = detect_file_type(io.BytesIO(data), document["file"]).mime_type
        located: dict[int | tuple[str, ...], str] = {}
        for block in extract(io.BytesIO(data), mime).document.blocks:
            key = block.page if block.page is not None else tuple(block.heading_path[1:])
            located[key] = f"{located.get(key, '')}\n{block.text}"
        texts[document["id"]] = located
    return texts


def main() -> int:
    questions = load_questions(QUESTIONS)
    problems = missing_evidence(questions, corpus_text())
    counts = Counter(q.type.value for q in questions)
    print(f"{len(questions)} questions: " + ", ".join(f"{n} {t}" for t, n in counts.items()))
    for problem in problems:
        print(f"  MISSING {problem}")
    print("all evidence found" if not problems else f"{len(problems)} not found")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
