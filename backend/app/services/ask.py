"""Asking a question in a conversation (TASK-11.02).

    validate → store the user's message → condense (follow-ups) → retrieve in the
    conversation's knowledge base → answer with validated citations → store the assistant
    message, its citations and the usage events

* The request is checked (retrieval options) **before** anything is written.
* The user's message is committed first, so it survives any later failure; the
  conversation's activity time is bumped, and a conversation still called
  ``DEFAULT_TITLE`` is named after its first question.
* On failure after that point, a **FAILED** assistant message is stored (with the usage of
  the calls that did happen) and the error is raised: a model failure becomes 503
  ``LLM_UNAVAILABLE``; retrieval's own 503s and 409s keep their codes.
* The assistant message records the answer outcome (answered / not found / withheld), the
  "no valid citations" flag, model, prompt version, tokens, latencies (retrieval, rerank,
  generation, total) and a retrieval trace with ids, ranks and scores only: never document
  text, never the question.
* Usage events (priced, ADR-041): QUERY_REWRITE when a follow-up was condensed,
  QUERY_EMBEDDING when the meaning search ran, LLM_COMPLETION when the answer model was
  called; all tied to the assistant message.

Neither the question nor the answer is ever logged.
"""

import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.errors import ConflictError, UpstreamUnavailableError
from app.core.logging import get_logger
from app.core.tenancy import OrgContext
from app.models import (
    AnswerOutcome,
    Conversation,
    Message,
    MessageCitation,
    MessageRole,
    MessageStatus,
    UsageEvent,
    UsageEventType,
)
from app.rag.chunking.tokens import ApproximateTokenCounter
from app.rag.embeddings import EmbeddingProvider
from app.rag.embeddings.profiles import ProfileRegistry
from app.rag.embeddings.sparse import SparseEncoder
from app.rag.generation.answer import Answer, AnswerGenerator, AnswerStatus
from app.rag.generation.condense import Condensed, QuestionCondenser
from app.rag.generation.context import ContextBuilder
from app.rag.index.vector_index import VectorIndex
from app.rag.llm import ChatMessage, LLMError, LLMProvider
from app.rag.llm.base import Role
from app.rag.retrieval.pipeline import RetrievalConfig, RetrievalPipeline, RetrievalResult
from app.rag.retrieval.rerank import Reranker
from app.rag.retrieval.scope import resolve_search_scope
from app.rag.retrieval.trace import RetrievalTrace
from app.services.conversations import DEFAULT_TITLE, ConversationService
from app.services.usage import PriceTable, completion_event, usage_event

logger = get_logger("cortex.ask")

FAILED_ANSWER = "The answer could not be generated. Please try again."
TITLE_MAX = 200
_OUTCOMES = {
    AnswerStatus.ANSWERED: AnswerOutcome.ANSWERED,
    AnswerStatus.NOT_FOUND: AnswerOutcome.NOT_FOUND,
    AnswerStatus.WITHHELD: AnswerOutcome.WITHHELD,
}
_ROLES: dict[MessageRole, Role] = {MessageRole.USER: "user", MessageRole.ASSISTANT: "assistant"}


class ConversationFullError(ConflictError):
    default_code = "CONVERSATION_FULL"
    default_message = "This conversation has reached its message limit. Start a new conversation."


class LLMUnavailableHttpError(UpstreamUnavailableError):
    default_code = "LLM_UNAVAILABLE"
    default_message = "The answer could not be generated right now. Please retry."


@dataclass(frozen=True, slots=True)
class AskServices:
    """What asking needs from the application (``app.state``)."""

    embedder: EmbeddingProvider
    sparse_encoder: SparseEncoder
    index: VectorIndex
    reranker: Reranker
    profiles: ProfileRegistry
    llm: LLMProvider


@dataclass(slots=True)
class AskResult:
    user_message: Message
    assistant_message: Message
    citations: list[MessageCitation]
    usage: list[UsageEvent] = field(default_factory=list)


def title_from(question: str) -> str:
    line = " ".join(question.split())
    return line if len(line) <= TITLE_MAX else line[: TITLE_MAX - 1].rstrip() + "…"


def _ms(value: float | None) -> int | None:
    return None if value is None else max(0, round(value))


class AskService:
    def __init__(self, session: AsyncSession, settings: Settings, services: AskServices) -> None:
        self._session = session
        self._settings = settings
        self._services = services
        self._prices = PriceTable.from_settings(settings.pricing)

    async def ask(
        self,
        ctx: OrgContext,
        conversation_id: uuid.UUID,
        content: str,
        overrides: dict[str, Any],
    ) -> AskResult:
        conversation = await ConversationService(self._session).get(ctx, conversation_id)
        config = RetrievalConfig.from_settings(self._settings.rag).with_overrides(**overrides)
        await self._check_room(conversation.id)
        question = content.strip()
        first_question = not await self._has_messages(conversation.id)
        history = await self._history(conversation.id)

        user_message = Message(
            conversation_id=conversation.id, role=MessageRole.USER, content=question
        )
        self._session.add(user_message)
        conversation.updated_at = datetime.now(UTC)
        if first_question and conversation.title == DEFAULT_TITLE:
            conversation.title = title_from(question)
        await self._session.commit()
        # Read before anything can roll back: a rollback expires these objects, and reading
        # an expired attribute would need a database round trip outside async code.
        ids = (conversation.id, user_message.id)

        started = time.perf_counter()
        condensed: Condensed | None = None
        try:
            condensed = await QuestionCondenser.from_settings(
                self._services.llm, self._settings.rag
            ).condense(question, history)
            trace = RetrievalTrace()
            retrieved = await self._retrieve(ctx, conversation, condensed, config, trace)
            answer = await AnswerGenerator(
                self._services.llm,
                ContextBuilder(budget=self._settings.rag.context_max_tokens),
            ).answer(condensed.standalone_query, retrieved.chunks)
        except Exception as exc:
            await self._session.rollback()
            await self._store_failure(ctx, *ids, condensed, started, exc)
            if isinstance(exc, LLMError):
                raise LLMUnavailableHttpError from exc
            raise

        return await self._store_answer(
            ctx, conversation, user_message, condensed, config, trace, retrieved, answer, started
        )

    # --- steps ------------------------------------------------------------------------------

    async def _check_room(self, conversation_id: uuid.UUID) -> None:
        """Room for a question and its answer (TASK-11.05). The conversation row stays locked
        until the question is committed, so simultaneous questions are counted one after the
        other and cannot together pass the limit."""
        await self._session.execute(
            select(Conversation.id).where(Conversation.id == conversation_id).with_for_update()
        )
        count = await self._session.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.conversation_id == conversation_id)
        )
        if (count or 0) + 2 > self._settings.chat.max_messages_per_conversation:
            raise ConversationFullError

    async def _has_messages(self, conversation_id: uuid.UUID) -> bool:
        found = await self._session.scalar(
            select(Message.id).where(Message.conversation_id == conversation_id).limit(1)
        )
        return found is not None

    async def _history(self, conversation_id: uuid.UUID) -> list[ChatMessage]:
        """The last completed messages, oldest first (failed answers are left out)."""
        limit = self._settings.rag.condense_history_messages
        if limit == 0:
            return []
        rows: Sequence[Message] = (
            await self._session.scalars(
                select(Message)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.status == MessageStatus.COMPLETE,
                )
                .order_by(Message.created_at.desc(), Message.id.desc())
                .limit(limit)
            )
        ).all()
        return [ChatMessage(_ROLES[m.role], m.content) for m in reversed(rows)]

    async def _retrieve(
        self,
        ctx: OrgContext,
        conversation: Conversation,
        condensed: Condensed,
        config: RetrievalConfig,
        trace: RetrievalTrace,
    ) -> RetrievalResult:
        services = self._services
        with trace.stage("scope"):
            scope = await resolve_search_scope(
                self._session, ctx, services.profiles, [conversation.knowledge_base_id]
            )
        return await RetrievalPipeline(
            embedder=services.embedder,
            sparse_encoder=services.sparse_encoder,
            index=services.index,
            reranker=services.reranker,
            session=self._session,
        ).run(scope, condensed.standalone_query, config, trace)

    async def _store_answer(
        self,
        ctx: OrgContext,
        conversation: Conversation,
        user_message: Message,
        condensed: Condensed,
        config: RetrievalConfig,
        trace: RetrievalTrace,
        retrieved: RetrievalResult,
        answer: Answer,
        started: float,
    ) -> AskResult:
        total_ms = (time.perf_counter() - started) * 1000
        user_message.standalone_query = condensed.standalone_query
        assistant = Message(
            id=uuid.uuid4(),
            conversation_id=conversation.id,
            role=MessageRole.ASSISTANT,
            content=answer.text,
            status=MessageStatus.COMPLETE,
            answer_status=_OUTCOMES[answer.status],
            no_valid_citations=answer.no_valid_citations,
            model=answer.model,
            prompt_version=answer.prompt_version,
            prompt_tokens=answer.usage.prompt_tokens if answer.usage else None,
            completion_tokens=answer.usage.completion_tokens if answer.usage else None,
            retrieval_latency_ms=_ms(trace.total_ms),
            rerank_latency_ms=_ms(trace.stages_ms.get("rerank")),
            generation_latency_ms=_ms(answer.latency_ms) if answer.model else None,
            total_latency_ms=_ms(total_ms),
            retrieval_trace=self._trace(condensed, config, trace, retrieved, answer),
        )
        citations = [
            MessageCitation(
                message_id=assistant.id,
                marker=c.marker,
                chunk_id=c.chunk_id,
                document_id=c.document_id,
                document_filename=c.document_filename,
                page_start=c.page_start,
                page_end=c.page_end,
                section_path=c.section_path,
                snippet=c.snippet,
                relevance_score=c.relevance_score,
            )
            for c in answer.citations
        ]
        usage = self._usage(ctx, assistant.id, condensed, config, trace, answer)
        self._session.add(assistant)
        self._session.add_all(citations)
        self._session.add_all(usage)
        await self._session.commit()
        # Database defaults (created_at) are read back now, not lazily later.
        await self._session.refresh(user_message)
        await self._session.refresh(assistant)
        logger.info(
            "ask.answered",
            outcome=assistant.answer_status,
            no_valid_citations=answer.no_valid_citations,
            citations=len(citations),
            dropped_markers=len(answer.dropped_markers),
            condensed=condensed.condensed,
            total_ms=assistant.total_latency_ms,
        )
        return AskResult(user_message, assistant, citations, usage)

    async def _store_failure(
        self,
        ctx: OrgContext,
        conversation_id: uuid.UUID,
        user_message_id: uuid.UUID,
        condensed: Condensed | None,
        started: float,
        exc: Exception,
    ) -> Message | None:
        """The FAILED assistant message (and the rewrite's usage, if it ran). Never masks
        the original error: a failure to store this is logged and the original raised."""
        try:
            assistant = Message(
                id=uuid.uuid4(),
                conversation_id=conversation_id,
                role=MessageRole.ASSISTANT,
                content=FAILED_ANSWER,
                status=MessageStatus.FAILED,
                total_latency_ms=_ms((time.perf_counter() - started) * 1000),
                retrieval_trace={"error": type(exc).__name__},
            )
            user = await self._session.get(Message, user_message_id)
            if user is not None and condensed is not None:
                user.standalone_query = condensed.standalone_query
            self._session.add(assistant)
            if condensed is not None and condensed.model is not None:
                self._session.add(
                    self._rewrite_event(ctx, assistant.id, condensed, condensed.model)
                )
            conv = await self._session.get(Conversation, conversation_id)
            if conv is not None:
                conv.updated_at = datetime.now(UTC)
            await self._session.commit()
        except Exception:
            await self._session.rollback()
            logger.exception("ask.failure_not_stored", error=type(exc).__name__)
            return None
        logger.warning("ask.failed", error=type(exc).__name__)
        return assistant

    # --- records ----------------------------------------------------------------------------

    def _trace(
        self,
        condensed: Condensed,
        config: RetrievalConfig,
        trace: RetrievalTrace,
        retrieved: RetrievalResult,
        answer: Answer,
    ) -> dict[str, Any]:
        """Ids, ranks and scores for debugging and evaluation; never text."""
        return {
            "condensed": condensed.condensed,
            "mode": config.mode,
            "rerank": config.rerank,
            "stages_ms": dict(trace.stages_ms),
            "counts": dict(trace.counts),
            "chunks": [
                {
                    "chunk_id": str(chunk.chunk_id),
                    "score": chunk.score,
                    "dense_rank": retrieved.provenance[chunk.chunk_id].dense_rank,
                    "sparse_rank": retrieved.provenance[chunk.chunk_id].sparse_rank,
                    "fused_score": retrieved.provenance[chunk.chunk_id].fused_score,
                    "rerank_score": retrieved.provenance[chunk.chunk_id].rerank_score,
                }
                for chunk in retrieved.chunks
            ],
            "sources": answer.sources,
            "omitted": [str(i) for i in answer.omitted],
            "dropped_markers": list(answer.dropped_markers),
            "truncated": answer.truncated,
        }

    def _usage(
        self,
        ctx: OrgContext,
        message_id: uuid.UUID,
        condensed: Condensed,
        config: RetrievalConfig,
        trace: RetrievalTrace,
        answer: Answer,
    ) -> list[UsageEvent]:
        events: list[UsageEvent] = []
        if condensed.model is not None:
            events.append(self._rewrite_event(ctx, message_id, condensed, condensed.model))
        if "dense_embed" in trace.stages_ms:
            embeddings = self._settings.embeddings
            events.append(
                usage_event(
                    self._prices,
                    event_type=UsageEventType.QUERY_EMBEDDING,
                    organization_id=ctx.organization_id,
                    user_id=ctx.user_id,
                    provider=embeddings.provider,
                    model=self._services.embedder.model,
                    # Estimated: the provider does not report query tokens (free locally).
                    input_tokens=ApproximateTokenCounter().count(condensed.standalone_query),
                    latency_ms=trace.stages_ms["dense_embed"],
                    message_id=message_id,
                )
            )
        if answer.model is not None:
            events.append(
                completion_event(
                    self._prices,
                    event_type=UsageEventType.LLM_COMPLETION,
                    organization_id=ctx.organization_id,
                    user_id=ctx.user_id,
                    provider=self._settings.llm.provider,
                    model=answer.model,
                    usage=answer.usage,
                    latency_ms=answer.latency_ms,
                    message_id=message_id,
                )
            )
        return events

    def _rewrite_event(
        self, ctx: OrgContext, message_id: uuid.UUID, condensed: Condensed, model: str
    ) -> UsageEvent:
        return completion_event(
            self._prices,
            event_type=UsageEventType.QUERY_REWRITE,
            organization_id=ctx.organization_id,
            user_id=ctx.user_id,
            provider=self._settings.llm.provider,
            model=model,
            usage=condensed.usage,
            latency_ms=condensed.latency_ms,
            message_id=message_id,
        )
