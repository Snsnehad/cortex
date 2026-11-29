# Ingestion benchmark

How fast a document goes through the worker's CPU-bound pipeline stages, and how much memory
that takes (TASK-07.07). Measured 2026-11-29.

## How to run it

From `backend/` on the host:

```
uv run python -m benchmarks.ingestion --sizes 5 20 50
```

In the worker image (production-like; the script is piped in because the image does not
contain it):

```
docker compose -f infra/compose/docker-compose.yml --profile workers run --rm -T --no-deps worker python - --sizes 5 20 50 < backend/benchmarks/ingestion.py
```

Add `-e CORTEX_EMBEDDINGS__THREADS=2` (or other settings) to compare configurations.

## What is measured

`backend/benchmarks/ingestion.py` generates PDFs of dense running text (45 lines, ~500
words per page) and runs, per document: **extract + clean** (pypdf), **chunk** (512-token
chunks, 64 overlap, the model's exact tokenizer), **dense embedding** (bge-small-en-v1.5,
ONNX via fastembed, local batch 4, arena off) and **BM25**. PostgreSQL and Qdrant writes are
not included (see the end-to-end figure below).

**Peak memory** is the process's high-water mark from the operating system (Linux `VmHWM`,
Windows peak working set), never a sample between calls (TASK-07.05 showed that sampling
misses the peak). It only grows, so sizes run smallest first and each row shows the peak so
far.

## Hardware

| | |
|---|---|
| CPU | AMD Ryzen 5 5500U, 6 cores / 12 threads, 2.1 GHz base (laptop) |
| RAM | 5.9 GB |
| Host OS | Windows 10 Pro 22H2 (10.0.19045), Python 3.12.16 |
| Docker | Docker Desktop on WSL2 (kernel 6.18), VM with 12 CPUs and ~2.8 GB RAM |
| Worker container | `cortex-backend:dev`, Linux x86_64, `mem_limit` 768m (ADR-029) |

## Results

### Worker image (the configuration that runs in production), 1 ONNX thread

Models loaded in 10.0 s; peak after loading 330 MiB.

| pages | chunks | tokens | extract s | chunk s | embed s | BM25 s | total s | pages/s | chunks/s | peak MiB |
|---|---|---|---|---|---|---|---|---|---|---|
| 5 | 10 | 4284 | 0.2 | 0.5 | 15.0 | 0.0 | 15.8 | 0.32 | 0.63 | 435 |
| 20 | 40 | 17289 | 0.2 | 0.8 | 36.7 | 0.0 | 37.8 | 0.53 | 1.06 | 459 |
| 50 | 100 | 43299 | 0.3 | 1.9 | 92.5 | 0.2 | 94.9 | 0.53 | 1.05 | 462 |

(The 5-page row includes the first inferences after loading, which are slower.)

### Worker image, 2 ONNX threads

| pages | chunks | tokens | extract s | chunk s | embed s | BM25 s | total s | pages/s | chunks/s | peak MiB |
|---|---|---|---|---|---|---|---|---|---|---|
| 20 | 40 | 17289 | 0.2 | 1.0 | 22.8 | 0.0 | 24.0 | 0.83 | 1.67 | 440 |

### Host (Windows), 1 ONNX thread

Models loaded in 2.6 s (files already cached); peak after loading 277 MiB.

| pages | chunks | tokens | extract s | chunk s | embed s | BM25 s | total s | pages/s | chunks/s | peak MiB |
|---|---|---|---|---|---|---|---|---|---|---|
| 5 | 10 | 4284 | 0.1 | 0.2 | 7.6 | 0.0 | 7.9 | 0.63 | 1.26 | 337 |
| 20 | 40 | 17289 | 0.1 | 1.0 | 22.8 | 0.0 | 24.0 | 0.83 | 1.67 | 340 |
| 50 | 100 | 43299 | 0.3 | 2.5 | 64.5 | 0.1 | 67.3 | 0.74 | 1.49 | 341 |

### End to end (TASK-07.05)

A 30-page PDF uploaded through the API (containerised API and worker): READY 116 s after
upload (68 chunks; the worker logged 57 s for the document itself), container peak 482 MiB.
The rest of the 116 s is queueing, the poll interval and the first model load in a fresh
worker process.

## Findings

- **Embedding is ~95 % of the time.** Extraction, chunking with the exact tokenizer and BM25
  together take under 5 %: speeding up anything else does not matter.
- **About 1 chunk/s per worker process** in the container with one ONNX thread (~0.5 dense
  pages/s); the Windows host is ~1.5x faster with the same settings (no virtualisation).
- **Two ONNX threads: +60 % (1.67 chunks/s) with no extra memory.** The default stays at one
  thread to leave the laptop's other cores alone; `CORTEX_EMBEDDINGS__THREADS=2` is the first
  knob to turn when ingestion speed matters.
- **Memory is flat in document size**: ~460 MiB peak for 5 to 50 pages in the container
  (the model dominates; batches of 4 keep attention small, ADR-029). Text and chunks of a
  50-page document add a few MiB.
- Model loading takes 10 s in a fresh container process (5 s with 2 threads) and happens
  once per worker process (recycled every 50 tasks).
