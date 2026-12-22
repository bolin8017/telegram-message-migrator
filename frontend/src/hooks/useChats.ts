import { useQuery } from '@tanstack/react-query';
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
