"""Request/response models for asking in a conversation (TASK-11.02)."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.models import (
    AnswerOutcome,
    Message,
    MessageCitation,
    MessageRole,
    MessageStatus,
)
from app.rag.retrieval.dense import MAX_QUERY_CHARACTERS
from app.rag.retrieval.pipeline import MAX_FINAL_K, Mode
from app.schemas.requests import RequestModel

Question = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUERY_CHARACTERS)
]


class AskOptions(RequestModel):
    """Retrieval choices for this question; omitted ones take the server's settings."""

    model_config = ConfigDict(extra="forbid")

    mode: Mode | None = None
    final_k: Annotated[int, Field(ge=1, le=MAX_FINAL_K)] | None = None
    rerank: bool | None = Field(
        default=None, description="true only where the server enables reranking."
    )


class AskRequest(RequestModel):
    model_config = ConfigDict(extra="forbid")

    content: Question
    options: AskOptions | None = None

    def overrides(self) -> dict[str, object]:
        return self.options.model_dump() if self.options else {}


class CitationOut(BaseModel):
    marker: int
    document_id: uuid.UUID | None  # None once the document is deleted
    document_filename: str
    page_start: int | None
    page_end: int | None
    section_path: str | None
    snippet: str
    relevance_score: float | None

    @classmethod
    def from_domain(cls, citation: MessageCitation) -> "CitationOut":
        return cls(
            marker=citation.marker,
            document_id=citation.document_id,
            document_filename=citation.document_filename,
            page_start=citation.page_start,
            page_end=citation.page_end,
            section_path=citation.section_path,
            snippet=citation.snippet,
            relevance_score=citation.relevance_score,
        )


class LatencyOut(BaseModel):
    retrieval_ms: int | None
    rerank_ms: int | None
    generation_ms: int | None
    total_ms: int | None


class UsageOut(BaseModel):
    prompt_tokens: int | None  # the answer model's
    completion_tokens: int | None
    cost_usd: Decimal  # every AI call made for this answer (rewrite, embedding, answer)


class MessageOut(BaseModel):
    id: uuid.UUID
    role: MessageRole
    content: str
    status: MessageStatus
    created_at: datetime
    standalone_query: str | None = None  # user messages: what was searched
    answer_status: AnswerOutcome | None = None  # assistant messages
    no_valid_citations: bool | None = None
    model: str | None = None
    prompt_version: str | None = None
    citations: list[CitationOut] = Field(default_factory=list)
    latency: LatencyOut | None = None
    usage: UsageOut | None = None

    @classmethod
    def from_domain(
        cls,
        message: Message,
        citations: Sequence[MessageCitation] = (),
        cost_usd: Decimal = Decimal("0.000000"),
    ) -> "MessageOut":
        """``cost_usd``: the total of the message's usage events (assistant messages)."""
        assistant = message.role is MessageRole.ASSISTANT
        return cls(
            id=message.id,
            role=message.role,
            content=message.content,
            status=message.status,
            created_at=message.created_at,
            standalone_query=message.standalone_query,
            answer_status=message.answer_status,
            no_valid_citations=message.no_valid_citations,
            model=message.model,
            prompt_version=message.prompt_version,
            citations=[
                CitationOut.from_domain(c) for c in sorted(citations, key=lambda c: c.marker)
            ],
            latency=(
                LatencyOut(
                    retrieval_ms=message.retrieval_latency_ms,
                    rerank_ms=message.rerank_latency_ms,
                    generation_ms=message.generation_latency_ms,
                    total_ms=message.total_latency_ms,
                )
                if assistant
                else None
            ),
            usage=(
                UsageOut(
                    prompt_tokens=message.prompt_tokens,
                    completion_tokens=message.completion_tokens,
                    cost_usd=cost_usd,
                )
                if assistant
                else None
            ),
        )


class AskResponse(BaseModel):
    user_message: MessageOut
    assistant_message: MessageOut
