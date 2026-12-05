import { useEffect, useRef } from 'react';

interface UseSSEOptions {
  url: string | null;
  events: Record<string, (data: unknown) => void>;
  onError?: (retriesExhausted: boolean) => void;
  onOpen?: () => void;
  /**
   * Events after which the stream is over. The server closes the connection
   * after them; without this the hook would read that as an error and
   * reconnect forever.
   */
  closeOn?: readonly string[];
}

const MAX_BACKOFF = 30_000;
const MAX_RETRIES = 10;

export function useSSE({ url, events, onError, onOpen, closeOn }: UseSSEOptions) {
  // Latest handlers, read at dispatch time, so a re-render with new callbacks
  // does not tear down and reopen the connection. Updated in an effect (refs
  // must not be written during render); it is declared before the connecting
  // effect, so the refs are current when the connection opens.
  const eventsRef = useRef(events);
  const onErrorRef = useRef(onError);
  const onOpenRef = useRef(onOpen);
  const closeOnRef = useRef(closeOn);
  useEffect(() => {
    eventsRef.current = events;
    onErrorRef.current = onError;
    onOpenRef.current = onOpen;
    closeOnRef.current = closeOn;
  });

  useEffect(() => {
    if (!url) return;

    let backoff = 1000;
    let retries = 0;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    let es: EventSource | null = null;
    let disposed = false;
    let finished = false; // a closeOn event arrived: the stream ended normally

    function connect() {
      if (disposed) return;

      es = new EventSource(url!, { withCredentials: true });

      es.onopen = () => {
        backoff = 1000;
        retries = 0;
        onOpenRef.current?.();
      };

      es.onerror = () => {
        es?.close();
        es = null;
        if (finished) return;
        if (!disposed && retries < MAX_RETRIES) {
          retries++;
          onErrorRef.current?.(false);
          retryTimer = setTimeout(connect, backoff);
          backoff = Math.min(backoff * 2, MAX_BACKOFF);
        } else if (!disposed) {
          console.error(`[useSSE] Retries exhausted (${MAX_RETRIES}) for ${url}`);
          onErrorRef.current?.(true);
        }
      };

      // Read from ref at dispatch time so callers always get the latest handler
      const source = es;
      const names = new Set([...Object.keys(eventsRef.current), ...(closeOnRef.current ?? [])]);
      for (const eventName of names) {
        source.addEventListener(eventName, (e) => {
          const handler = eventsRef.current[eventName];
          if (handler) {
            try {
              const data: unknown = JSON.parse((e as MessageEvent).data);
              handler(data);
            } catch {
              console.error('[useSSE] Failed to parse event:', eventName, (e as MessageEvent).data);
            }
          }
          if (closeOnRef.current?.includes(eventName)) {
            finished = true;
            source.close();
          }
        });
      }
    }

    connect();

    return () => {
      disposed = true;
      if (retryTimer !== null) clearTimeout(retryTimer);
      es?.close();
    };
  }, [url]);
}
