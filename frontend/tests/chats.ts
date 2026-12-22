import type { ChatInfo } from '../src/types/api';

export function chat(id: number, title: string, fields: Partial<ChatInfo> = {}): ChatInfo {
  return {
    id,
    title,
    type: 'group',
    unread_count: 0,
    last_message_date: null,
    is_self: false,
    can_post: true,
    ...fields,
  };
}
