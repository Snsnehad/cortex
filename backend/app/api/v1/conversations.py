"""/api/v1/orgs/{org_id}/conversations (TASK-11.01): a member's own chat threads.

Any member may use these routes; every conversation is private to its creator (the
service looks it up by organization, user and id). Asking: POST .../messages (TASK-11.02).
"""

import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.dependencies.database import DbSession
from app.dependencies.orgs import OrgContextDep
from app.dependencies.pagination import CursorCodecDep, PageParams
from app.dependencies.rate_limit import RateLimitsDep
from app.dependencies.settings import SettingsDep
from app.schemas.conversations import ConversationCreate, ConversationOut, ConversationRename
from app.schemas.messages import AskRequest, AskResponse, MessageOut
from app.schemas.pagination import Page
from app.services.ask import AskService, AskServices
from app.services.conversations import ConversationService

router = APIRouter(prefix="/orgs/{org_id}/conversations", tags=["conversations"])


def get_conversation_service(session: DbSession) -> ConversationService:
    return ConversationService(session)


Conversations = Annotated[ConversationService, Depends(get_conversation_service)]


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ConversationOut)
async def create_conversation(
    body: ConversationCreate, ctx: OrgContextDep, service: Conversations
) -> ConversationOut:
    created = await service.create(ctx, knowledge_base_id=body.knowledge_base_id, title=body.title)
    return ConversationOut.from_domain(created)


@router.get("", response_model=Page[ConversationOut])
async def list_conversations(
    ctx: OrgContextDep,
    page: PageParams,
    codec: CursorCodecDep,
    service: Conversations,
    knowledge_base_id: Annotated[
        uuid.UUID | None, Query(description="Only this knowledge base's conversations.")
    ] = None,
) -> Page[ConversationOut]:
    result = await service.list(ctx, knowledge_base_id=knowledge_base_id, page=page, codec=codec)
    return Page[ConversationOut].from_result(result, ConversationOut.from_domain)


@router.get("/{conversation_id}", response_model=ConversationOut)
async def get_conversation(
    conversation_id: uuid.UUID, ctx: OrgContextDep, service: Conversations
) -> ConversationOut:
    return ConversationOut.from_domain(await service.get(ctx, conversation_id))


@router.patch("/{conversation_id}", response_model=ConversationOut)
async def rename_conversation(
    conversation_id: uuid.UUID,
    body: ConversationRename,
    ctx: OrgContextDep,
    service: Conversations,
) -> ConversationOut:
    return ConversationOut.from_domain(await service.rename(ctx, conversation_id, body.title))


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: uuid.UUID, ctx: OrgContextDep, service: Conversations
) -> Response:
    await service.delete(ctx, conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{conversation_id}/messages",
    status_code=status.HTTP_201_CREATED,
    response_model=AskResponse,
)
async def ask(
    conversation_id: uuid.UUID,
    body: AskRequest,
    ctx: OrgContextDep,
    session: DbSession,
    settings: SettingsDep,
    request: Request,
    rate_limits: RateLimitsDep,
) -> AskResponse:
    """Ask a question (TASK-11.02): the answer, its citations, latencies and cost. On a model
    failure the question is kept with a FAILED answer, and 503 LLM_UNAVAILABLE is returned."""
    # Per user, minute and hour (TASK-11.05). Fails closed: each question costs model calls.
    user = str(ctx.user_id)
    await rate_limits.check(rate_limits.ask_user_minute, user)
    await rate_limits.check(rate_limits.ask_user_hour, user)
    state = request.app.state
    services = AskServices(
        embedder=state.embedder,
        sparse_encoder=state.sparse_encoder,
        index=state.vector_index,
        reranker=state.reranker,
        profiles=state.profiles,
        llm=state.llm,
    )
    result = await AskService(session, settings, services).ask(
        ctx, conversation_id, body.content, body.overrides()
    )
    return AskResponse(
        user_message=MessageOut.from_domain(result.user_message),
        assistant_message=MessageOut.from_domain(
            result.assistant_message,
            result.citations,
            sum((e.cost_usd for e in result.usage), Decimal("0.000000")),
        ),
    )


@router.get("/{conversation_id}/messages", response_model=Page[MessageOut])
async def list_messages(
    conversation_id: uuid.UUID,
    ctx: OrgContextDep,
    page: PageParams,
    codec: CursorCodecDep,
    service: Conversations,
) -> Page[MessageOut]:
    """The conversation's history, oldest first, citations and cost embedded (TASK-11.04)."""
    result = await service.messages(ctx, conversation_id, page=page, codec=codec)
    return Page[MessageOut].from_result(
        result, lambda item: MessageOut.from_domain(item.message, item.citations, item.cost_usd)
    )
