"""Retrieval evaluation (TASK-14.03): Recall@5, Recall@10, MRR and latency per mode.

    uv run python -m scripts.eval_retrieval             # all modes
    uv run python -m scripts.eval_retrieval --modes dense hybrid

Needs the Compose services (PostgreSQL, Qdrant) and the built corpus
(``scripts.eval_corpus``). Everything runs in a **throwaway** place: a new database
(``cortex_eval_…``, migrated, dropped afterwards), Qdrant collections with their own prefix
(dropped afterwards) and a temporary folder for the uploaded files. The developer's own data
is never touched.

The corpus goes through the worker's real ingestion (``_ingest``: extract, clean, chunk,
embed with the configured local model, BM25, index), then each question goes through the
real ``RetrievalPipeline`` once per mode, asking for 10 results. Per mode: Recall@5/@10 and
MRR overall and by question type, latency percentiles (after one warm-up query), and the top
score of answerable vs unanswerable questions. The results go to ``eval/runs/`` as JSON
(ignored by git) and the tables to stdout.
"""

import argparse
import asyncio
import hashlib
import io
import json
import statistics
import sys
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import psycopg
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.tenancy import OrgContext
from app.database.session import create_engine, create_session_factory
from app.models import OrgRole, User
from app.rag.evaluation.questions import EvalQuestion, QuestionType, load_questions
from app.rag.evaluation.retrieval import (
    Located,
    QuestionScore,
    percentile,
    score_question,
    summarise,
)
from app.rag.index.services import IndexingServices
from app.rag.retrieval.pipeline import RetrievalConfig, RetrievalPipeline
from app.rag.retrieval.rerank import Reranker, create_reranker
from app.rag.retrieval.scope import SearchScope, resolve_search_scope
from app.rag.retrieval.trace import RetrievalTrace
from app.services.documents import DocumentService
from app.services.knowledge_bases import KnowledgeBaseService
from app.services.organizations import OrganizationService
from app.storage.local import LocalStorage
from app.uploads import ReceivedFile
from app.uploads.detect import detect_file_type
from app.workers.base import Outcome, run_job
from app.workers.tasks import _ingest
from scripts.eval_corpus import CORPUS, MANIFEST
from scripts.eval_questions import QUESTIONS

BACKEND = Path(__file__).resolve().parents[1]
RUNS = MANIFEST.parent / "runs"
MODEL_CACHE = BACKEND.parent / "model_cache"
FINAL_K = 10
KS = (5, 10)

Factory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True, slots=True)
class Mode:
    name: str
    overrides: dict[str, Any]

    @property
    def reranks(self) -> bool:
        return bool(self.overrides.get("rerank"))


MODES = (
    Mode("dense", {"mode": "dense"}),
    Mode("sparse", {"mode": "sparse"}),
    Mode("hybrid", {"mode": "hybrid"}),
    # The server's default reranking: the best 10 fused candidates reordered.
    Mode("hybrid+rerank", {"mode": "hybrid", "rerank": True, "rerank_top_n": 10}),
    # A wider pool for the reranker: the best 30.
    Mode("hybrid+rerank30", {"mode": "hybrid", "rerank": True, "rerank_top_n": 30}),
)


def config_for(base: RetrievalConfig, mode: Mode) -> RetrievalConfig:
    config = replace(base, final_k=FINAL_K, min_score=None, rerank=False, rerank_allowed=True)
    return config.with_overrides(**mode.overrides)


# --- the throwaway place ------------------------------------------------------------------------


@contextmanager
def scratch_database(settings: Settings) -> Any:
    """A new, migrated database; yields its name; dropped afterwards."""
    db = settings.database
    name = f"cortex_eval_{uuid.uuid4().hex[:10]}"
    admin = psycopg.conninfo.make_conninfo(
        host=db.host,
        port=db.port,
        user=db.user,
        password=db.password.get_secret_value(),
        dbname="postgres",
    )
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        config = Config(str(BACKEND / "alembic.ini"))
        config.attributes["database_url"] = db.model_copy(update={"name": name}).url
        config.attributes["skip_logging_setup"] = True
        command.upgrade(config, "head")
        yield name
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


def eval_settings(base: Settings, database: str, storage: Path) -> Settings:
    return base.model_copy(
        update={
            "database": base.database.model_copy(update={"name": database}),
            "qdrant": base.qdrant.model_copy(
                update={"collection_prefix": f"eval_{uuid.uuid4().hex[:10]}_"}
            ),
            "storage": base.storage.model_copy(update={"backend": "local", "local_root": storage}),
            "embeddings": base.embeddings.model_copy(update={"cache_dir": str(MODEL_CACHE)}),
        }
    )


async def drop_collections(settings: Settings) -> None:
    prefix = settings.qdrant.collection_prefix
    async with httpx.AsyncClient(base_url=settings.qdrant.url, timeout=10) as client:
        listed = (await client.get("/collections")).json()["result"]["collections"]
        for collection in listed:
            if collection["name"].startswith(prefix):
                await client.delete(f"/collections/{collection['name']}")


# --- indexing the corpus ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CorpusFile:
    id: str  # the manifest's document id
    name: str
    data: bytes


@dataclass(slots=True)
class Indexed:
    scope: SearchScope
    documents: dict[uuid.UUID, str]  # Cortex document id → corpus document id
    seconds: float
    organization_id: uuid.UUID
    knowledge_base_id: uuid.UUID
    owner_id: uuid.UUID  # the owner has no usable password


async def index_corpus(
    factory: Factory,
    settings: Settings,
    indexing: IndexingServices,
    storage: LocalStorage,
    files: Sequence[CorpusFile],
) -> Indexed:
    """One organization, one knowledge base, every file through the worker's ingestion."""
    started = time.perf_counter()
    async with factory() as session:
        # No usable password: "!" is not a hash any check accepts; nobody signs in.
        owner = User(email="evaluation@example.invalid", password_hash="!", full_name="Eval")  # noqa: S106
        session.add(owner)
        await session.flush()
        organization = await OrganizationService(session).add_with_owner("Evaluation", owner=owner)
        await session.commit()
    ctx = OrgContext(organization_id=organization.id, user=owner, role=OrgRole.OWNER)
    async with factory() as session:
        kb = await KnowledgeBaseService(session, settings).create(
            ctx,
            name="Evaluation corpus",
            description=None,
            chunk_size_tokens=None,
            chunk_overlap_tokens=None,
        )
        await session.commit()
    documents: dict[uuid.UUID, str] = {}
    for item in files:
        detected = detect_file_type(io.BytesIO(item.data), item.name)
        upload = ReceivedFile(
            filename=item.name,
            declared_content_type=detected.mime_type,
            size_bytes=len(item.data),
            sha256=hashlib.sha256(item.data).hexdigest(),
            file=io.BytesIO(item.data),
        )
        async with factory() as session:
            added = await DocumentService(session, storage).add(
                ctx, kb.knowledge_base.id, upload, detected
            )
        result = await run_job(
            added.job.id,
            _ingest,
            factory=factory,
            settings=settings.worker,
            storage=storage,
            config=settings,
            indexing=indexing,
        )
        if result.outcome is not Outcome.SUCCEEDED:
            raise RuntimeError(f"{item.name} was not indexed: {result.error_code}")
        documents[added.document.id] = item.id
    async with factory() as session:
        scope = await resolve_search_scope(session, ctx, indexing.registry)
    return Indexed(
        scope,
        documents,
        time.perf_counter() - started,
        organization.id,
        kb.knowledge_base.id,
        owner.id,
    )


@dataclass(frozen=True, slots=True)
class Evaluation:
    """The indexed corpus and what is needed to search it."""

    settings: Settings
    factory: Factory
    indexing: IndexingServices
    reranker: Reranker
    indexed: Indexed


@asynccontextmanager
async def indexed_corpus(
    base: Settings, database: str, folder: Path, files: Sequence[CorpusFile], name: str
) -> AsyncIterator[Evaluation]:
    """Index ``files`` in ``database`` (migrated) with uploads under ``folder``; afterwards
    close the models and drop the Qdrant collections."""
    settings = eval_settings(base, database, folder)
    engine = create_engine(settings, application_name=name)
    indexing = IndexingServices.create(settings)
    reranker = create_reranker(settings)
    try:
        factory = create_session_factory(engine)
        indexed = await index_corpus(factory, settings, indexing, LocalStorage(folder), files)
        print(f"Indexed {len(files)} documents in {indexed.seconds:.0f} s", file=sys.stderr)
        yield Evaluation(settings, factory, indexing, reranker, indexed)
    finally:
        await reranker.aclose()
        await indexing.aclose()
        await engine.dispose()
        await drop_collections(settings)


def run_isolated[T](base: Settings, work: Callable[[str, Path], Coroutine[Any, Any, T]]) -> T:
    """``work(database, folder)`` with a new migrated database and a temporary folder, both
    removed afterwards. The database is made before the event loop: Alembic runs its own."""
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":  # psycopg's async mode needs the selector loop on Windows
        kwargs["loop_factory"] = asyncio.SelectorEventLoop
    with (
        tempfile.TemporaryDirectory(prefix="cortex-eval-") as folder,
        scratch_database(base) as database,
    ):
        return asyncio.run(work(database, Path(folder)), **kwargs)


# --- asking the questions -----------------------------------------------------------------------


@dataclass(slots=True)
class ModeResult:
    mode: str
    scores: list[QuestionScore] = field(default_factory=list)
    latency_ms: list[float] = field(default_factory=list)
    stages_ms: dict[str, list[float]] = field(default_factory=dict)
    top_score: dict[str, list[float]] = field(
        default_factory=lambda: {"answerable": [], "unanswerable": []}
    )


Retrieve = Callable[[str, RetrievalConfig], Awaitable[tuple[list[Located], RetrievalTrace]]]


def retriever(
    factory: Factory,
    indexing: IndexingServices,
    reranker: Reranker,
    indexed: Indexed,
) -> Retrieve:
    async def retrieve(question: str, config: RetrievalConfig) -> tuple[list[Located], Any]:
        async with factory() as session:
            pipeline = RetrievalPipeline(
                embedder=indexing.embedder,
                sparse_encoder=indexing.sparse,
                index=indexing.index,
                reranker=reranker,
                session=session,
            )
            result = await pipeline.run(indexed.scope, question, config)
        located = [
            Located(
                document=indexed.documents[chunk.document_id],
                page_start=chunk.page_start,
                page_end=chunk.page_end,
                section_path=chunk.section_path,
                score=chunk.score,
            )
            for chunk in result.chunks
        ]
        return located, result.trace

    return retrieve


async def evaluate_mode(
    retrieve: Retrieve,
    mode: Mode,
    config: RetrievalConfig,
    questions: Sequence[EvalQuestion],
) -> ModeResult:
    result = ModeResult(mode.name)
    await retrieve(questions[0].question, config)  # warm-up: models load, caches fill
    for question in questions:
        ranked, trace = await retrieve(question.question, config)
        result.latency_ms.append(trace.total_ms or 0.0)
        for stage, ms in trace.stages_ms.items():
            result.stages_ms.setdefault(stage, []).append(ms)
        kind = "unanswerable" if question.type is QuestionType.UNANSWERABLE else "answerable"
        result.top_score[kind].append(ranked[0].score if ranked else float("nan"))
        if question.gold:
            result.scores.append(score_question(question, ranked))
    return result


# --- reporting ----------------------------------------------------------------------------------


def report(result: ModeResult) -> dict[str, Any]:
    by_type: dict[str, Any] = {}
    for kind in sorted({s.type for s in result.scores}):
        summary = summarise([s for s in result.scores if s.type == kind], KS)
        by_type[kind] = {
            "questions": summary.questions,
            "recall": summary.recall,
            "mrr": summary.mrr,
        }
    overall = summarise(result.scores, KS)
    latency = result.latency_ms
    return {
        "mode": result.mode,
        "questions": overall.questions,
        "recall": overall.recall,
        "mrr": overall.mrr,
        "by_type": by_type,
        "latency_ms": {
            "p50": percentile(latency, 50),
            "p95": percentile(latency, 95),
            "p99": percentile(latency, 99),
            "mean": statistics.fmean(latency),
        },
        "stages_mean_ms": {k: statistics.fmean(v) for k, v in result.stages_ms.items()},
        "top_score_median": {
            k: statistics.median(v) if v else None for k, v in result.top_score.items()
        },
        "misses_at_10": [s.question_id for s in result.scores if s.recall_at(10) < 1],
        "per_question": [asdict(s) for s in result.scores],
    }


def tables(reports: Sequence[dict[str, Any]]) -> str:
    lines = [
        "| Mode | Recall@5 | Recall@10 | MRR | p50 ms | p95 ms |",
        "|---|---|---|---|---|---|",
    ]
    for r in reports:
        lines.append(
            f"| {r['mode']} | {r['recall'][5]:.3f} | {r['recall'][10]:.3f} | {r['mrr']:.3f} "
            f"| {r['latency_ms']['p50']:.0f} | {r['latency_ms']['p95']:.0f} |"
        )
    kinds = sorted({kind for r in reports for kind in r["by_type"]})
    lines += ["", "| Mode | " + " | ".join(f"{k} R@5 / MRR" for k in kinds) + " |"]
    lines.append("|---|" + "---|" * len(kinds))
    for r in reports:
        cells = [
            f"{r['by_type'][k]['recall'][5]:.2f} / {r['by_type'][k]['mrr']:.2f}" for k in kinds
        ]
        lines.append(f"| {r['mode']} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def load_files(manifest: Path = MANIFEST, corpus: Path = CORPUS) -> list[CorpusFile]:
    documents = json.loads(manifest.read_text(encoding="utf-8"))["documents"]
    files = []
    for document in documents:
        data = (corpus / document["file"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != document["sha256"]:
            raise RuntimeError(f"{document['file']} is not the pinned file: rebuild the corpus")
        files.append(CorpusFile(document["id"], document["file"], data))
    return files


async def run(modes: Sequence[Mode], base: Settings, database: str, folder: Path) -> dict[str, Any]:
    """Index the corpus and ask every question in every mode, in database ``database``
    (already migrated) with files under ``folder``."""
    questions = load_questions(QUESTIONS)
    files = load_files()
    async with indexed_corpus(base, database, folder, files, "cortex-eval-retrieval") as ev:
        settings, indexed = ev.settings, ev.indexed
        retrieve = retriever(ev.factory, ev.indexing, ev.reranker, indexed)
        base_config = RetrievalConfig.from_settings(settings.rag)
        reports = []
        for mode in modes:
            started = time.perf_counter()
            result = await evaluate_mode(retrieve, mode, config_for(base_config, mode), questions)
            reports.append(report(result))
            print(f"  {mode.name}: {time.perf_counter() - started:.0f} s", file=sys.stderr)
    return {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "questions": len(questions),
        "answerable": sum(1 for q in questions if q.gold),
        "final_k": FINAL_K,
        "settings": {
            "embedding_model": settings.embeddings.model,
            "chunk_size_tokens": settings.rag.chunk_size_tokens,
            "chunk_overlap_tokens": settings.rag.chunk_overlap_tokens,
            "top_k_dense": base_config.top_k_dense,
            "top_k_sparse": base_config.top_k_sparse,
            "fused_k": base_config.fused_k,
            "rrf_k": base_config.rrf_k,
            "reranker_model": settings.rag.reranker_model,
        },
        "indexing_seconds": round(indexed.seconds, 1),
        "modes": reports,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    names = [m.name for m in MODES]
    parser.add_argument("--modes", nargs="+", choices=names, default=names)
    args = parser.parse_args(argv)
    modes = [m for m in MODES if m.name in args.modes]
    base = Settings()
    results = run_isolated(base, lambda database, folder: run(modes, base, database, folder))
    RUNS.mkdir(parents=True, exist_ok=True)
    out = RUNS / f"retrieval-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(tables(results["modes"]))
    print(f"\nFull results: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
