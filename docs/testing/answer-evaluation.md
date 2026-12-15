# Answer evaluation

Whether Cortex's answers cite the right places, refuse when the documents hold no answer, and say only what their sources support (TASK-14.04). Retrieval quality is in [retrieval-evaluation.md](retrieval-evaluation.md).

## Results

**Not measured yet.** Answers come from the language model, and no model endpoint or key is configured (blocker B-03 in `TASK_TRACKER.md`). The runner and its metrics are written and tested with a scripted model (below); the numbers go here after the first real run.

## What is measured

Each of the 50 questions of [eval/README.md](../../eval/README.md) is answered the way the ask endpoint answers a first question in a conversation: retrieval with the server's settings (by default hybrid, 6 chunks, no reranking), the versioned answer prompt, the citation mapper. Then:

| Measure | Over | Meaning |
|---|---|---|
| Answered | 42 answerable questions | Share given an answer, not the not-found sentence |
| Refused although answerable | 42 answerable | Share answered "I could not find the answer…" |
| **Refused when unanswerable** | 8 unanswerable | Share correctly refused (should be 100%) |
| **Citation precision** | citations in answered answerable questions | Share pointing at a gold place of their question: same document and an overlapping gold page, or the gold section (the relevance rule of the retrieval evaluation) |
| Answers with a correct citation | answered answerable | At least one citation is correct |
| Facts covered by citations | facts of answered answerable | A multi-hop answer citing only one of its two places covers half |
| Answers without citations | answered answerable | Count; the app warns the user on such answers |
| **Faithfulness** | every answer that is not a refusal | The judge's verdict: supported / partially supported / unsupported |

Citation precision is strict: a citation of a page that also states the fact but was not labelled gold counts as wrong. The questions were checked for repeated statements (ADR-059), so this should be rare, but a low figure is worth reading by hand before blaming the answer.

## The faithfulness judge

A language model reads the question, the same numbered sources the answer was written from, and the answer, and replies with JSON: `supported` (every factual claim is stated in or follows directly from the sources), `partially_supported` (the main claim is, another is not) or `unsupported` (the main claim is not), with the unsupported claims listed. It judges support by the sources only: not whether the answer is true elsewhere, complete or correct against the reference answer. Prompt version `faithfulness-v1`, temperature 0 (`backend/app/rag/evaluation/answers.py`). A reply that is not that JSON is recorded as not judged, never guessed.

Caveats (ADR-060):

* The judge is a model: its verdicts are an estimate. Read a sample of verdicts against the answers and sources (the run's JSON has all three) before trusting the rates.
* By default the judge is the answer model itself, which tends to approve its own wording. `--judge-model` sets a different, ideally stronger, model.
* An answer to an unanswerable question can be faithful (it repeats what the sources say about something nearby) and still wrong to give: that is what the refusal rate measures.

## Running it

From `backend/`, with the Compose services up, the corpus built, and a real model configured (`CORTEX_LLM__*` in `.env`; the fake model is refused):

```powershell
uv run python -m scripts.eval_answers --limit 5
uv run python -m scripts.eval_answers
uv run python -m scripts.eval_answers --judge-model gpt-4o
```

Like the retrieval evaluation it indexes the corpus into a throwaway database and collections (about 10 minutes here) and removes them afterwards. The summary table goes to stdout; every answer, its citations, the judge's verdict and unsupported claims, the token counts and (with `CORTEX_PRICING__MODELS` set) the cost go to `eval/runs/answers-<time>.json`, ignored by git. A question whose model call fails is recorded as `failed` and the run goes on.

**Cost.** Up to 100 model calls: one answer per question and one judgement per answer. Each call sends at most the 6,000-token context plus the prompt, so at most about 700,000 input and 70,000 output tokens in all, usually about half that. At $0.15 / $0.60 per million input / output tokens (the gpt-4o-mini example in the settings; check your provider's current prices) that is under $0.20 for a full run. A different judge model is billed at its own price.

## Tests

`tests/unit/test_answer_metrics.py` (the judge's reply format and every scoring rule) and `tests/integration/test_eval_answers.py` (the runner on a tiny corpus with real PostgreSQL, Qdrant and pipeline and a scripted model: a correct citation, a wrong one, a refusal, a judge reply that is not JSON, a model failure, a question with no sources).
