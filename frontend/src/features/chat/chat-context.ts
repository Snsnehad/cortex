/** What the chat layout shares with its pages (TASK-12.09). */

import { useOutletContext } from 'react-router'

import type { Schemas } from '@/api'
import type { RequestState } from '@/hooks/use-request'

type Conversation = Schemas['ConversationOut']

export interface ChatContext {
  orgId: string
  /** The organization's knowledge bases, to choose from and to name conversations by. */
  knowledgeBases: RequestState<Schemas['KnowledgeBaseOut'][]>
  retryKnowledgeBases: () => void
  conversationChanged: (conversation: Conversation) => void
  conversationRemoved: (conversationId: string) => void
}

export function useChat() {
  return useOutletContext<ChatContext>()
}
