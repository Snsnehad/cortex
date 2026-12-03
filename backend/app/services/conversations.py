"""Conversations (TASK-11.01, API_SPECIFICATION.md "Conversations & chat").

* Any member may create conversations in a knowledge base of their organization; each one
  is **private to its creator**. Reads, renames and deletes look the conversation up by
  (organization, user, id), so someone else's conversation, in the same organization or
  not, is 404 ``CONVERSATION_NOT_FOUND``, the same as an id that does not exist.
* Creating locks the knowledge base ``FOR SHARE`` (as uploads do): a knowledge base being
  deleted at that moment cannot gain a conversation. An unknown, deleted or foreign
  knowledge base is 404 ``KNOWLEDGE_BASE_NOT_FOUND``.
* Without a title, a conversation is called ``DEFAULT_TITLE``; the ask endpoint
  (TASK-11.02) may then name it after the first question.
* Lists are newest activity first (``updated_at``, bumped by each message and by renames),
  keyset-paginated; the cursor is bound to the user and the knowledge-base filter.
* Delete is a **hard** delete: messages and citations go with it (database cascade); usage
  events stay (no foreign key, ADR on usage history).
"""

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.core.pagination import CursorCodec, PageResult
from app.core.tenancy import OrgContext
from app.models import Conversation, Message, MessageCitation, UsageEvent
from app.repositories.conversations import ConversationRepository
from app.repositories.knowledge_bases import KnowledgeBaseRepository
from app.repositories.pagination import KeysetOrder, PageRequest, fetch_page
from app.services.knowledge_bases import KnowledgeBaseNotFoundError

DEFAULT_TITLE = "New conversation"
RECENT_FIRST = KeysetOrder(Conversation.updated_at, Conversation.id, descending=True)
OLDEST_FIRST = KeysetOrder(Message.created_at, Message.id, descending=False)


class ConversationNotFoundError(NotFoundError):
    default_code = "CONVERSATION_NOT_FOUND"
    default_message = "Conversation not found."


@dataclass(slots=True)
class MessageWithDetails:
    message: Message
    citations: list[MessageCitation] = field(default_factory=list)
    cost_usd: Decimal = Decimal("0.000000")


class ConversationService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._repository = ConversationRepository(session)
        self._knowledge_bases = KnowledgeBaseRepository(session)

    async def create(
        self, ctx: OrgContext, *, knowledge_base_id: uuid.UUID, title: str | None
    ) -> Conversation:
        knowledge_base = await self._knowledge_bases.get_active(
            ctx.organization_id, knowledge_base_id, for_share=True
        )
        if knowledge_base is None:
            raise KnowledgeBaseNotFoundError
        conversation = Conversation(
            organization_id=ctx.organization_id,
            knowledge_base_id=knowledge_base.id,
            user_id=ctx.user_id,
            title=title or DEFAULT_TITLE,
        )
        self._repository.add(conversation)
        await self._session.commit()
        await self._session.refresh(conversation)
        return conversation

    async def list(
        self,
        ctx: OrgContext,
        *,
        knowledge_base_id: uuid.UUID | None,
        page: PageRequest,
        codec: CursorCodec,
    ) -> PageResult[Conversation]:
        result: PageResult[Conversation] = await fetch_page(
            self._session,
            self._repository.visible_query(ctx.organization_id, ctx.user_id, knowledge_base_id),
            RECENT_FIRST,
            page=page,
            # Bound to the user and the filter: a cursor cannot be replayed by someone else
            # or with another filter (400 INVALID_CURSOR).
            scope=(
                f"convs:org={ctx.organization_id}:user={ctx.user_id}"
                f":kb={knowledge_base_id or ''}:updated:desc"
            ),
            codec=codec,
        )
        return result

    async def get(self, ctx: OrgContext, conversation_id: uuid.UUID) -> Conversation:
        conversation = await self._repository.get_visible(
            ctx.organization_id, ctx.user_id, conversation_id
        )
        if conversation is None:
            raise ConversationNotFoundError
        return conversation

    async def rename(self, ctx: OrgContext, conversation_id: uuid.UUID, title: str) -> Conversation:
        conversation = await self.get(ctx, conversation_id)
        conversation.title = title
        await self._session.commit()
        await self._session.refresh(conversation)
        return conversation

    async def delete(self, ctx: OrgContext, conversation_id: uuid.UUID) -> None:
        conversation = await self.get(ctx, conversation_id)
        await self._repository.delete(conversation)
        await self._session.commit()

    async def messages(
        self,
        ctx: OrgContext,
        conversation_id: uuid.UUID,
        *,
        page: PageRequest,
        codec: CursorCodec,
    ) -> PageResult[MessageWithDetails]:
        """The conversation's messages, oldest first (TASK-11.04), each assistant message
        with its citations and cost. Three queries per page, whatever its size."""
        conversation = await self.get(ctx, conversation_id)
        result: PageResult[Message] = await fetch_page(
            self._session,
            select(Message).where(Message.conversation_id == conversation.id),
            OLDEST_FIRST,
            page=page,
            # Bound to the conversation and its creator (cursors are readable).
            scope=f"msgs:conv={conversation.id}:user={ctx.user_id}:created:asc",
            codec=codec,
        )
        ids = [m.id for m in result.items]
        citations: dict[uuid.UUID, list[MessageCitation]] = defaultdict(list)
        costs: dict[uuid.UUID, Decimal] = {}
        if ids:
            for citation in await self._session.scalars(
                select(MessageCitation).where(MessageCitation.message_id.in_(ids))
            ):
                citations[citation.message_id].append(citation)
            rows = await self._session.execute(
                select(UsageEvent.message_id, func.sum(UsageEvent.cost_usd))
                .where(
                    UsageEvent.organization_id == ctx.organization_id,
                    UsageEvent.message_id.in_(ids),
                )
                .group_by(UsageEvent.message_id)
            )
            costs = {mid: total for mid, total in rows if mid is not None}
        return PageResult(
            items=[
                MessageWithDetails(m, citations[m.id], costs.get(m.id, Decimal("0.000000")))
                for m in result.items
            ],
            next_cursor=result.next_cursor,
            has_more=result.has_more,
        )
