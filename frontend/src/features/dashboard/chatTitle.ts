import type { TFunction } from 'i18next';
import type { ChatInfo } from '../../types/api';

/** What a chat is called in the interface. */
export function chatTitle(chat: Pick<ChatInfo, 'title' | 'is_self'>, t: TFunction): string {
  if (chat.is_self) return t('chats.savedMessages');
  return chat.title || t('chats.deletedAccount');
}
