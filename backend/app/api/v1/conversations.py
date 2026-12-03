"""/api/v1/orgs/{org_id}/conversations (TASK-11.01): a member's own chat threads.

Any member may use these routes; every conversation is private to its creator (the
service looks it up by organization, user and id). Messages and asking: TASK-11.02.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.dependencies.database import DbSession
from app.dependencies.orgs import OrgContextDep
from app.dependencies.pagination import CursorCodecDep, PageParams
from app.schemas.conversations import ConversationCreate, ConversationOut, ConversationRename
from app.schemas.pagination import Page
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
