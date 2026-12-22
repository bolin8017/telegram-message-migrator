import { useTranslation } from 'react-i18next';
import { serverText } from '../../i18n/serverText';
import { useLiveStore } from '../../stores/liveStore';
import { useSSE } from '../../hooks/useSSE';

function formatTime(timestamp: number, language: string): string {
  const date = new Date(timestamp);
  return date.toLocaleTimeString(language, {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });
}

export default function EventFeed() {
  const { t, i18n } = useTranslation();
  const active = useLiveStore((s) => s.active);
  const events = useLiveStore((s) => s.events);
  const addEvent = useLiveStore((s) => s.addEvent);
  const setActive = useLiveStore((s) => s.setActive);

  // ── SSE connection (only when live is active) ─────────
  useSSE({
    url: active ? '/api/live/events' : null,
    events: {
      live_message: (data) =>
        addEvent({
          type: 'message',
          data: data as Record<string, unknown>,
          timestamp: Date.now(),
        }),
      live_error: (data) =>
        addEvent({
          type: 'error',
          data: data as Record<string, unknown>,
          timestamp: Date.now(),
        }),
      live_stopped: () => setActive(false),
    },
    closeOn: ['live_stopped'],
    onError: (retriesExhausted) =>
      addEvent({
        type: 'error',
        data: {
          detail: retriesExhausted
            ? t('live.lost')
            : t('live.retrying'),
        },
        timestamp: Date.now(),
      }),
  });

  // ── Empty state ───────────────────────────────────────
  if (events.length === 0) {
    return (
      <div className="card bg-base-100 shadow-xs">
        <div className="card-body">
          <h2 className="card-title text-lg">{t('live.feed')}</h2>
          <div className="flex items-center justify-center py-8 text-base-content/50">
            {active
              ? t('live.waiting')
              : t('live.noEvents')}
          </div>
        </div>
      </div>
    );
  }

  // ── Event list ────────────────────────────────────────
  return (
    <div className="card bg-base-100 shadow-xs">
      <div className="card-body">
        <h2 className="card-title text-lg">{t('live.feed')}</h2>
        <div className="max-h-96 overflow-y-auto space-y-1">
          {events.map((event, index) => {
            const isError = event.type === 'error';
            const { message_id: id, status, reason, detail, error } = event.data as {
              message_id?: number;
              status?: string;
              reason?: string;
              detail?: string;
              error?: string;
            };

            return (
              <div
                key={`${event.timestamp}-${index}`}
                className={`flex items-start gap-2 text-sm px-2 py-1.5 rounded ${
                  isError ? 'bg-error/10' : 'hover:bg-base-200'
                }`}
              >
                {/* Status dot */}
                <span
                  className={`mt-1.5 h-2 w-2 rounded-full shrink-0 ${
                    isError ? 'bg-error' : 'bg-success'
                  }`}
                />

                {/* Timestamp */}
                <span className="text-base-content/50 shrink-0 font-mono text-xs mt-0.5">
                  {formatTime(event.timestamp, i18n.language)}
                </span>

                {/* Content */}
                <div className="min-w-0 flex-1">
                  {isError ? (
                    <span className="text-error">{serverText(detail ?? error ?? 'Unknown error')}</span>
                  ) : status === 'skipped' ? (
                    <span>{t('live.messageSkipped', { id, reason: serverText(reason ?? 'no reason given') })}</span>
                  ) : (
                    <span>{t('live.messageSent', { id })}</span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
