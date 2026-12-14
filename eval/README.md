# Evaluation corpus

The documents the retrieval and answer evaluation (TASK-14.02–14.04) runs on: 10 documents, 451 PDF pages, in PDF, Word and Markdown, every one public domain or under a permissive licence. Chosen to resemble what Cortex is for (company policies, a security standard, how-to guides), and to contain what tests retrieval: form and control identifiers, numbers in tables, near-duplicate wording across related documents (the three NIST guides; the three IRS publications), and headings to cite.

The files are **not committed**. [`manifest.json`](manifest.json) pins each source by URL (git sources at a fixed commit) and SHA-256, and the build is byte-for-byte reproducible. From `backend/`:

```powershell
uv run python -m scripts.eval_corpus            # download what is missing (about 9 MB), build, verify
uv run python -m scripts.eval_corpus --offline  # build and verify from sources already downloaded
```

Sources go to `eval/corpus/sources/`, documents to `eval/corpus/` (both ignored by git). A source that changed upstream, or a build that no longer gives the pinned bytes or page count, stops the run. Adding a document: add its entry to the manifest, then `--record` writes its hashes and page count.

| File | Format | Size | Publisher | Licence |
|---|---|---|---|---|
| NIST.SP.800-63-4.pdf — Digital Identity Guidelines | PDF | 96 pages | NIST | Public domain in the US (17 U.S.C. §105) |
| NIST.SP.800-63B-4.pdf — Authentication and Authenticator Management | PDF | 129 pages | NIST | Public domain in the US |
| NIST.SP.800-61r3.pdf — Incident Response Recommendations | PDF | 48 pages | NIST | Public domain in the US |
| irs-p15-2026.pdf — Publication 15, Employer's Tax Guide | PDF | 59 pages | IRS | Public domain in the US |
| irs-p463-2025.pdf — Publication 463, Travel, Gift, and Car Expenses | PDF | 62 pages | IRS | Public domain in the US |
| irs-p334-2025.pdf — Publication 334, Tax Guide for Small Business | PDF | 57 pages | IRS | Public domain in the US |
| pep-0008-style-guide.docx — PEP 8, Style Guide for Python Code | DOCX (converted) | 43 sections | PEP authors | Public domain (stated in the PEP) |
| pep-0257-docstring-conventions.docx — PEP 257, Docstring Conventions | DOCX (converted) | 11 sections | PEP authors | Public domain (stated in the PEP) |
| google-code-review-guide.md — How to Do a Code Review | Markdown (7 pages joined) | 49 sections | Google LLC | CC BY 3.0, attribution in the file |
| twelve-factor-app.md — The Twelve-Factor App | Markdown (13 pages joined) | 26 sections | Adam Wiggins | MIT, notice in the file |

Notes:

* **US government works** are public domain in the United States; outside it they may still be protected by copyright. The corpus is used here for testing, not redistributed: the repository holds only the manifest.
* **Converted documents.** No public-domain Word documents of a useful size were found, so two PEPs are converted from reStructuredText: section titles become Word headings, literal blocks keep their lines, links and roles keep their words. The Markdown pages are joined under one title with each page's top heading on level 2. Both state their source and changes in the file, as CC BY asks.
* **Pages** exist only in PDFs. Gold labels (TASK-14.02) use pages for PDFs and section headings for the others, which is what Cortex's citations show for each format.
* Two IRS PDFs make pypdf log "fontTools is required…" for one heading font; the text extracts all the same, and the API extracts it the same way (fontTools is not a dependency).

Licences were checked on 2026-12-14 against each source's own statement (`licence_url` in the manifest).

## Questions (TASK-14.02)

[`questions.jsonl`](questions.jsonl): 50 questions, one JSON object per line: 16 factual, 9 keyword (an identifier, form number or exact term: `RS.MA-01`, `Form 8829`, `SIGTERM`), 9 paraphrase (little wording in common with the answer), 8 multi-hop (two facts in two places, sometimes two documents) and 8 unanswerable (near misses: an AAL4 that does not exist, the 2027 wage base in a 2026 publication, Tokyo per diem rates in a publication that mentions Tokyo only in an example). Every document is asked about.

```json
{"id": "q31", "type": "multi_hop", "question": "...", "answer": "...",
 "gold": [{"fact": 1, "document": "nist-sp-800-63b-4", "pages": [41]},
          {"fact": 2, "document": "nist-sp-800-63b-4", "pages": [44]}],
 "evidence": [{"document": "nist-sp-800-63b-4", "page": 41, "text": "The limit of 100 attempts is an upper bound"}, ...]}
```

* **gold**: where the answer is. PDFs by **physical page counted from 1** (what Cortex stores on chunks and shows in citations, not the number printed on the page); Word and Markdown documents by section path below the document title. `pages` lists every page that states the fact (not tables of contents, indexes or mere cross-references). Entries with the same `fact` are alternatives (the mileage rate is in Publications 463 and 334); a multi-hop question has facts 1, 2, … and needs each.
* **evidence**: short quotations at their location. They make the labels checkable: `uv run python -m scripts.eval_questions` (in `backend/`, after building the corpus) looks each up in the text Cortex extracts and fails on any it cannot find. A test does the same where the corpus is built.
* **answer**: a reference answer for TASK-14.04; `null` for unanswerable questions, whose `note` says why the corpus cannot answer them.

**Review.** Written from the extracted text and checked three ways: every quotation found at its label by the script; every quotation searched for across the whole document, and the gold pages widened where the same statement appears elsewhere; and an independent read of each question against the text (a separate agent with only the questions and the text). That read found 13 problems, all fixed: an incomplete answer (the biometric limit of 5 attempts before delays), missing SHALL/SHOULD distinctions, equally good pages missing from gold (Publication 334 repeating the mileage rate, the 50% meals rule and the 2026 wage base), four "multi-hop" questions answered by one passage (relabelled factual and replaced by four that need two places), a paraphrase too close to the source wording, and an inaccurate note. Not reviewed by a person yet.
