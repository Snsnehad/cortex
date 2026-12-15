"""Answer evaluation (TASK-14.04): citation correctness, refusals and faithfulness.

    uv run python -m scripts.eval_answers                  # all 50 questions
    uv run python -m scripts.eval_answers --limit 5        # a cheap first try
    uv run python -m scripts.eval_answers --judge-model gpt-4o

**Calls the configured language model** (``CORTEX_LLM__*``): once per question to answer
and once per answer to judge, so it costs money with a paid provider (the token counts and,
with ``CORTEX_PRICING__MODELS`` set, the cost are reported). The fake model is refused.

Like ``scripts.eval_retrieval``, everything runs in a throwaway database, collections and
folder, removed afterwards. Each question is answered the way the ask endpoint answers a
first question: retrieval with the server's settings (``CORTEX_RAG__*``), then the answer
prompt and the citation mapper. Each answer that is not the not-found sentence then goes to
the judge (``app.rag.evaluation.answers``) with the sources it was given. The answers, their
citations and the verdicts go to ``eval/runs/answers-<time>.json`` for reading by hand.
"""

import argparse
import json
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.config import Settings
from app.rag.evaluation.answers import (
    JUDGE_PROMPT_VERSION,
    AnswerOutcome,
    AnswerScore,
    JudgeError,
    Verdict,
    judge,
    parse_judgement,
    score_answer,
    summarise_answers,
)
from app.rag.evaluation.questions import EvalQuestion, load_questions
from app.rag.evaluation.retrieval import Located
from app.rag.generation.answer import AnswerGenerator, AnswerStatus
from app.rag.generation.context import ContextBuilder
from app.rag.llm import LLMError, LLMProvider, Usage, create_llm
from app.rag.retrieval.pipeline import RetrievalConfig, RetrievalPipeline
from app.services.usage import PriceTable
from scripts.eval_questions import QUESTIONS
from scripts.eval_retrieval import RUNS, Evaluation, indexed_corpus, load_files, run_isolated

OUTCOMES = {
    AnswerStatus.ANSWERED: AnswerOutcome.ANSWERED,
    AnswerStatus.NOT_FOUND: AnswerOutcome.NOT_FOUND,
    AnswerStatus.WITHHELD: AnswerOutcome.WITHHELD,
}


@dataclass(slots=True)
class Tokens:
    prompt: int = 0
    completion: int = 0
    calls: int = 0

    def add(self, usage: Usage | None) -> None:
        self.calls += 1
        if usage is not None:
            self.prompt += usage.prompt_tokens
            self.completion += usage.completion_tokens


@dataclass(slots=True)
class Record:
    """One question: what was answered, where it cites, what the judge said."""

    score: AnswerScore
    question: str
    answer: str | None
    cited: list[dict[str, Any]]
    sources: int
    unsupported_claims: list[str] = field(default_factory=list)
    error: str | None = None  # the model's or the judge's failure, when there was one
    seconds: float = 0.0


async def answer_question(
    ev: Evaluation,
    llm: LLMProvider,
    judge_llm: LLMProvider,
    question: EvalQuestion,
    config: RetrievalConfig,
    tokens: dict[str, Tokens],
) -> Record:
    started = time.perf_counter()
    asked = " ".join(question.question.split())  # what the ask endpoint does with a first question
    async with ev.factory() as session:
        pipeline = RetrievalPipeline(
            embedder=ev.indexing.embedder,
            sparse_encoder=ev.indexing.sparse,
            index=ev.indexing.index,
            reranker=ev.reranker,
            session=session,
        )
        retrieved = await pipeline.run(ev.indexed.scope, asked, config)
    builder = ContextBuilder(budget=ev.settings.rag.context_max_tokens)
    try:
        answer = await AnswerGenerator(llm, builder).answer(asked, retrieved.chunks)
    except LLMError as exc:
        score = score_answer(question, AnswerOutcome.FAILED, [])
        return Record(score, asked, None, [], 0, error=f"answer: {exc}")
    if answer.model is not None:
        tokens["answer"].add(answer.usage)
    cited = [
        Located(
            document=ev.indexed.documents[c.document_id],
            page_start=c.page_start,
            page_end=c.page_end,
            section_path=c.section_path,
            score=c.relevance_score,
        )
        for c in answer.citations
    ]
    outcome = OUTCOMES[answer.status]
    verdict: Verdict | None = None
    claims: list[str] = []
    error = None
    if outcome is AnswerOutcome.ANSWERED:
        # The judge sees the same numbered sources the answer was written from.
        sources = builder.build(retrieved.chunks).text
        try:
            completion = await judge(judge_llm, asked, sources, answer.text)
            tokens["judge"].add(completion.usage)
            judgement = parse_judgement(completion.text)
            verdict, claims = judgement.verdict, list(judgement.unsupported_claims)
        except (LLMError, JudgeError) as exc:
            error = f"judge: {exc}"
    return Record(
        score_answer(question, outcome, cited, verdict),
        asked,
        answer.text,
        [
            {"marker": c.marker, **asdict(located)}
            for c, located in zip(answer.citations, cited, strict=True)
        ],
        answer.sources,
        claims,
        error,
        time.perf_counter() - started,
    )


def cost(prices: PriceTable, provider: str, model: str, used: Tokens) -> str | None:
    """The cost in US dollars, or None when the model has no price set."""
    if prices.price(model) is None:
        return None
    value: Decimal = prices.cost(provider, model, used.prompt, used.completion)
    return str(value)


async def run(
    base: Settings,
    database: str,
    folder: Path,
    questions: Sequence[EvalQuestion],
    judge_model: str | None,
) -> dict[str, Any]:
    files = load_files()
    llm = create_llm(base.llm)
    judge_settings = base.llm.model_copy(update={"model": judge_model}) if judge_model else base.llm
    judge_llm = create_llm(judge_settings) if judge_model else llm
    tokens = {"answer": Tokens(), "judge": Tokens()}
    config = RetrievalConfig.from_settings(base.rag)  # the server's own retrieval
    records: list[Record] = []
    try:
        async with indexed_corpus(base, database, folder, files, "cortex-eval-answers") as ev:
            for number, question in enumerate(questions, 1):
                record = await answer_question(ev, llm, judge_llm, question, config, tokens)
                records.append(record)
                print(
                    f"  {number}/{len(questions)} {question.id}: {record.score.outcome.value}"
                    f" {record.score.verdict.value if record.score.verdict else ''}",
                    file=sys.stderr,
                )
    finally:
        await llm.aclose()
        if judge_llm is not llm:
            await judge_llm.aclose()
    prices = PriceTable.from_settings(base.pricing)
    provider = base.llm.provider
    return {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "answer_model": llm.model,
        "judge_model": judge_llm.model,
        "judge_prompt": JUDGE_PROMPT_VERSION,
        "retrieval": {
            "mode": config.mode,
            "final_k": config.final_k,
            "rerank": config.rerank,
            "min_score": config.min_score,
            "context_max_tokens": base.rag.context_max_tokens,
        },
        "summary": summarise_answers([r.score for r in records]),
        "tokens": {k: asdict(v) for k, v in tokens.items()},
        "cost_usd": {
            "answer": cost(prices, provider, llm.model, tokens["answer"]),
            "judge": cost(prices, provider, judge_llm.model, tokens["judge"]),
        },
        "errors": [r.score.question_id for r in records if r.error],
        "records": [
            {**asdict(r), "score": {**asdict(r.score), "refused": r.score.refused}} for r in records
        ],
    }


def percent(value: object) -> str:
    return "n/a" if value is None else f"{float(value):.0%}"  # type: ignore[arg-type]


def table(results: dict[str, Any]) -> str:
    s = results["summary"]
    rows = [
        ("Answered (answerable questions)", percent(s["answered_rate"])),
        ("Refused although answerable", percent(s["false_refusal_rate"])),
        ("Refused when unanswerable", percent(s["refusal_rate_unanswerable"])),
        ("Citation precision", percent(s["citation_precision"])),
        ("Answers with a correct citation", percent(s["grounded_rate"])),
        ("Facts covered by citations", percent(s["fact_coverage"])),
        ("Answers without citations", str(s["uncited_answers"])),
        ("Faithfulness: supported", percent(s["faithfulness"]["supported"])),
        ("Faithfulness: partially supported", percent(s["faithfulness"]["partially_supported"])),
        ("Faithfulness: unsupported", percent(s["faithfulness"]["unsupported"])),
        ("Answers judged / not judged", f"{s['judged']} / {s['not_judged']}"),
    ]
    lines = ["| Measure | Value |", "|---|---|", *(f"| {a} | {b} |" for a, b in rows)]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--limit", type=int, help="only the first N questions")
    parser.add_argument("--judge-model", help="the judge's model (default: the answer model)")
    args = parser.parse_args(argv)
    base = Settings()
    if base.llm.provider == "fake":
        print("The fake model writes no real answers: set CORTEX_LLM__* first.", file=sys.stderr)
        return 2
    questions = load_questions(QUESTIONS)[: args.limit]
    results = run_isolated(
        base, lambda database, folder: run(base, database, folder, questions, args.judge_model)
    )
    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / f"answers-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(table(results))
    print(f"\nTokens: {results['tokens']}; cost (USD): {results['cost_usd']}")
    print(f"Full results: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
