/**
 * What a conversation page reads (TASK-12.09): the conversation and its whole history. A
 * conversation holds at most 200 messages (TASK-11.05), so the history is read in full, oldest
 * first, 100 per page; the page bound only guards against a cursor that never ends.
 */

import type { Api, Schemas } from '@/api'

export const MESSAGES_PER_PAGE = 100
export const MAX_MESSAGE_PAGES = 5
export const CONVERSATIONS_PER_PAGE = 30

export interface ConversationData {
  conversation: Schemas['ConversationOut']
  messages: Schemas['MessageOut'][]
}

export async function loadMessages(
  api: Pick<Api, 'conversations'>,
  orgId: string,
  conversationId: string,
): Promise<Schemas['MessageOut'][]> {
  const messages: Schemas['MessageOut'][] = []
  let cursor: string | null = null
  for (let page = 0; page < MAX_MESSAGE_PAGES; page++) {
    const result = await api.conversations.messages(orgId, conversationId, {
      limit: MESSAGES_PER_PAGE,
      cursor,
    })
    messages.push(...result.items)
    if (!result.has_more || !result.next_cursor) break
    cursor = result.next_cursor
  }
  return messages
}

export async function loadConversation(
  api: Pick<Api, 'conversations'>,
  orgId: string,
  conversationId: string,
): Promise<ConversationData> {
  const [conversation, messages] = await Promise.all([
    api.conversations.get(orgId, conversationId),
    loadMessages(api, orgId, conversationId),
  ])
  return { conversation, messages }
}

/** Newest activity first, as the API lists them; a changed one moves to the top. */
export function upsertConversation(
  list: Schemas['ConversationOut'][],
  conversation: Schemas['ConversationOut'],
): Schemas['ConversationOut'][] {
  return [conversation, ...list.filter((item) => item.id !== conversation.id)]
}
