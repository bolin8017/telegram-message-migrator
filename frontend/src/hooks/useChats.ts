import { useQuery, type QueryClient } from '@tanstack/react-query';
import { listChats } from '../api/chats';
import type { AccountKey } from '../types/api';

/** Every chat of an account, most recent first. */
export function useChats(account: AccountKey, enabled = true) {
  return useQuery({
    queryKey: ['chats', account],
    queryFn: async () => (await listChats(account)).chats,
    enabled,
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * Drop what was read from an account's slot. To be called when another Telegram
 * account may be in it: queries name the slot, not the account.
 */
export function forgetAccountData(client: QueryClient, account: AccountKey) {
  client.removeQueries({ predicate: (query) => query.queryKey.includes(account) });
}
