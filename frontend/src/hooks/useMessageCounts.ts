import { useEffect, useState } from 'react';
import { estimateCount } from '../api/transfer';
import type { AccountKey, ChatInfo } from '../types/api';
import type { TransferPace } from '../utils/duration';

interface Counts {
  /** Messages by "account:chat id"; null where Telegram did not say. */
  byChat: Record<string, number | null>;
  pace: TransferPace | null;
}

/**
 * How many messages these chats have, asked for one chat at a time: each
 * answer is a request to Telegram, and "select all" can mean hundreds.
 */
export function useMessageCounts(account: AccountKey, chats: ChatInfo[]) {
  const [counts, setCounts] = useState<Counts>({ byChat: {}, pace: null });
  const nextId = chats.find((chat) => !(`${account}:${chat.id}` in counts.byChat))?.id;

  useEffect(() => {
    if (nextId === undefined) return;
    let ignore = false;
    const store = (count: number | null, pace?: TransferPace) => {
      if (ignore) return;
      setCounts((known) => ({
        byChat: { ...known.byChat, [`${account}:${nextId}`]: count },
        pace: pace ?? known.pace,
      }));
    };
    estimateCount(nextId, account)
      .then((result) => store(result.error ? null : result.count, result.pace))
      .catch((err) => {
        console.error(`Could not count the messages of chat ${nextId}:`, err);
        store(null);
      });
    return () => {
      ignore = true;
    };
  }, [account, nextId]);

  const known = chats.map((chat) => counts.byChat[`${account}:${chat.id}`]);
  return {
    /** One entry per chat: undefined while not asked yet, null when unknown. */
    counts: known,
    counted: known.filter((count) => count !== undefined).length,
    pace: counts.pace,
  };
}
