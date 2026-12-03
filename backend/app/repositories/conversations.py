"""Data access for conversations (TASK-11.01). Repositories never commit.

A conversation is private to its creator: every query filters on the organization **and**
the user, so another member (an admin or the owner included) finds nothing, exactly as for
an id that does not exist. A conversation whose knowledge base has been deleted disappears
with it (the knowledge base's background deletion removes it for good).
"""

import uuid
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversation, KnowledgeBase


class ConversationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, conversation: Conversation) -> None:
        self._session.add(conversation)

    @staticmethod
    def visible_query(
        organization_id: uuid.UUID,
        user_id: uuid.UUID,
        knowledge_base_id: uuid.UUID | None = None,
    ) -> Select[Any]:
        """The user's own conversations in the organization, in live knowledge bases."""
        query = (
            select(Conversation)
            # The composite foreign key already guarantees the knowledge base is in the
            # conversation's organization.
            .join(KnowledgeBase, KnowledgeBase.id == Conversation.knowledge_base_id)
            .where(
                Conversation.organization_id == organization_id,
                Conversation.user_id == user_id,
                KnowledgeBase.deleted_at.is_(None),
            )
        )
        if knowledge_base_id is not None:
            query = query.where(Conversation.knowledge_base_id == knowledge_base_id)
        return query

    async def get_visible(
        self, organization_id: uuid.UUID, user_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Conversation | None:
        conversation: Conversation | None = await self._session.scalar(
            self.visible_query(organization_id, user_id).where(Conversation.id == conversation_id)
        )
        return conversation

    async def delete(self, conversation: Conversation) -> None:
        """Hard delete; the database cascades to its messages and citations."""
        await self._session.delete(conversation)
