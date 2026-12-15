# Retrieval evaluation

How well Cortex finds the passage that answers a question, per retrieval mode, and how long it takes (TASK-14.03). Measured 2026-12-15. Answer quality (citations, faithfulness, refusals) is TASK-14.04.

## Results

42 answerable questions (of 50: 8 have no answer in the corpus and are scored separately), 10 results asked for per question.

| Mode | Recall@5 | Recall@10 | MRR | p50 | p95 | p99 |
|---|---|---|---|---|---|---|
| dense | 0.786 | 0.857 | 0.646 | 46 ms | 63 ms | 79 ms |
| sparse (BM25) | 0.810 | 0.905 | 0.647 | 52 ms | 66 ms | 68 ms |
| **hybrid** (default) | 0.869 | 0.952 | 0.735 | 91 ms | 110 ms | 162 ms |
| hybrid + rerank, top 10 | 0.905 | 0.952 | 0.744 | 1,372 ms | 1,948 ms | 2,444 ms |
| hybrid + rerank, top 30 | **0.940** | **1.000** | **0.756** | 3,723 ms | 5,004 ms | 5,948 ms |

By question type (Recall@5 / MRR):

| Mode | factual (16) | keyword (9) | paraphrase (9) | multi-hop (8) |
|---|---|---|---|---|
| dense | 0.94 / 0.67 | 0.56 / 0.28 | 0.78 / 0.73 | 0.75 / 0.92 |
| sparse | **1.00** / 0.73 | 0.78 / 0.72 | 0.56 / 0.33 | 0.75 / 0.75 |
| hybrid | 0.94 / **0.83** | 0.67 / 0.61 | **1.00** / 0.60 | 0.81 / 0.83 |
| hybrid + rerank, top 10 | 0.94 / 0.72 | 0.78 / 0.72 | **1.00** / **0.76** | **0.88** / 0.79 |
| hybrid + rerank, top 30 | 0.94 / 0.72 | **1.00** / **0.80** | **1.00** / **0.76** | 0.81 / 0.77 |

The p99 figures are the largest of the 50 timed queries per mode, so treat them as a maximum, not a stable percentile. Each question is 1/42 = 0.024 of a recall figure: differences of one or two questions (0.02–0.05) between modes are within what a different question set could change.

## What the numbers say

* **Hybrid is the right default.** It beats both single retrievers on recall and MRR at under 100 ms. Each retriever covers the other's weak kind of question: BM25 finds keyword and identifier questions (`Form 8829`, `HTTPServerError`) that dense misses (keyword R@5 0.78 vs 0.56), and dense finds paraphrases that share few words with the text (0.78 vs 0.56). Fused, paraphrase R@5 reaches 1.00.
* **Reranking the default top 10 cannot raise Recall@10**: it only reorders the same ten chunks (`rerank_top_n` 10, ADR-034). It moves answers up (R@5 0.869 → 0.905) at **15×** the latency.
* **Reranking 30 candidates finds everything** (R@10 1.000, R@5 0.940), but costs 3.7 s median per search on this laptop's CPU (2 threads). That is too slow to be the default for interactive search here; it is the configuration to choose on a faster CPU or with a GPU.
* **Keyword questions are the hardest for every mode without the wide reranker.** Hybrid misses two of them even at 10: the CSF subcategory `RS.MA-01` (an identifier inside a table on page 35) and "Section 3.2.5", whose title also appears on the table-of-contents page, which is deliberately not a gold page. Why exactly they rank low has not been investigated.
* **Scores for "nothing relevant"** (for answer refusal in TASK-14.04): the median top score of the 8 unanswerable questions against the 42 answerable ones was 0.715 vs 0.784 for dense (cosine: hardly separable), 17.5 vs 23.2 for BM25, and **−0.28 vs 3.65 for the reranker** (its logits separate them well). The hybrid score is a reciprocal-rank sum (0.032 for both) and says nothing about relevance.

## Method

* **Corpus and questions**: the 10 documents and 50 questions of [eval/README.md](../../eval/README.md) (TASK-14.01, 14.02).
* **Relevance**: a chunk is relevant when it is in the gold document and its pages overlap a gold page (PDFs) or its section path below the document title equals the gold section (Word, Markdown; chunks never cross sections). For gold, pages are physical pages from 1, as Cortex records them.
* **Recall@k**: per question, the share of its facts found in the first k results (a fact is found when a chunk is relevant to any of its places), averaged over questions. **MRR**: mean of 1 / the rank of the first relevant chunk, 0 when none of the 10 is. Code: `backend/app/rag/evaluation/retrieval.py`.
* **Pipeline**: the corpus goes through the worker's real ingestion (`_ingest`: pypdf extraction, cleaning, 512-token chunks with 64 overlap, bge-small-en-v1.5 embeddings, BM25, Qdrant) into a throwaway database and collections; each question then runs through the real `RetrievalPipeline`, with the server's defaults except `final_k` 10 and no `min_score`: dense and BM25 top 40 each, RRF with k 60 and equal weights into 30 candidates, reranker `Xenova/ms-marco-MiniLM-L-6-v2` on 2 threads.
* **Latency**: the pipeline's own trace (`total_ms`: embedding, search, BM25 weighting, fusion, hydration from PostgreSQL, reranking), after one warm-up query per mode, so model loading is excluded. Measured in process on the host (Python 3.12, Windows), not through HTTP, so authentication, rate limiting and JSON add to what a client sees (TASK-14.05 measures the API under load). Mean stage times for hybrid: embed 24 ms, dense search 14 ms, BM25 weighting 22 ms, BM25 search 13 ms, hydration 18 ms; for reranking, the reranker itself is 1.3 s (top 10) or 3.8 s (top 30).
* **Indexing**: 10 documents, 451 PDF pages and 4 Word/Markdown files, in 632 s (10.5 min) on the host.

## Hardware

AMD Ryzen 5 5500U laptop (6 cores / 12 threads, 2.1 GHz), 5.9 GB RAM, Windows 10 Pro 22H2; PostgreSQL 17 and Qdrant 1.20 in Docker Desktop 29.9 (WSL2), on the same machine.

## Running it

From `backend/`, with the Compose services up and the corpus built (`uv run python -m scripts.eval_corpus`):

```powershell
uv run python -m scripts.eval_retrieval
uv run python -m scripts.eval_retrieval --modes dense hybrid
```

It creates a database named `cortex_eval_…` and Qdrant collections prefixed `eval_…`, and drops both at the end, together with the temporary upload folder: nothing of the developer's own data is read or changed. Indexing takes about 10 minutes here, all five modes another 5. The tables go to stdout and the full results (per question: the rank at which each fact was found) to `eval/runs/retrieval-<time>.json`, ignored by git. This report's run: `retrieval-20261215T094604Z.json`.

## Limits

* One corpus of 10 documents, mostly US government PDFs in English, and 42 answerable questions written by the same process that labelled them (an independent agent review, no human review yet; [eval/README.md](../../eval/README.md#questions-task-1402)). Numbers on other documents will differ.
* One run. Retrieval is deterministic for a given index, but latency varies with what else the laptop is doing.
* Only the default chunking (512/64) and fusion settings were measured; no tuning was done against these questions, so the numbers are not fitted to them.
