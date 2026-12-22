import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

/** Colours as Telegram gives them to chats without a picture. */
const CHATS = [
  { key: 'family', count: 1284, color: '#d45246' },
  { key: 'trips', count: 362, color: '#2996ad' },
  { key: 'climbing', count: 947, color: '#46a51f' },
  { key: 'recipes', count: 58, color: '#d67722' },
  { key: 'flat', count: 2310, color: '#8353cc' },
] as const;

type ChatKey = (typeof CHATS)[number]['key'];

const TICK_MS = 40;
const TICKS_PER_CHAT = 40;

const prefersReducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;

function Avatar({ name, color }: { name: string; color: string }) {
  return (
    <span
      aria-hidden="true"
      className="grid size-10 shrink-0 place-items-center rounded-full font-semibold text-white"
      style={{ backgroundColor: color }}
    >
      {[...name][0]}
    </span>
  );
}

/** What the tool does, to try out: chats picked on the left arrive, one after another, on the right. */
export default function MoveDemo() {
  const { t } = useTranslation();
  // Picked chats in their order, with how far each one is (in ticks).
  const [picked, setPicked] = useState<{ key: ChatKey; ticks: number }[]>([{ key: 'family', ticks: 0 }]);
  const isMoving = picked.some((chat) => chat.ticks < TICKS_PER_CHAT);

  useEffect(() => {
    if (!isMoving) return;
    const step = prefersReducedMotion() ? TICKS_PER_CHAT : 1;
    const timer = setInterval(() => {
      setPicked((chats) => {
        const current = chats.findIndex((chat) => chat.ticks < TICKS_PER_CHAT);
        return chats.map((chat, i) => (i === current ? { ...chat, ticks: chat.ticks + step } : chat));
      });
    }, TICK_MS);
    return () => clearInterval(timer);
  }, [isMoving]);

  return (
    <div role="group" aria-label={t('landing.demo.label')}>
      <div className="grid grid-cols-2 gap-3 sm:gap-5">
        <div className="rounded-box bg-base-100 border border-base-300 overflow-hidden">
          <p className="px-4 py-3 font-semibold border-b border-base-300">{t('landing.demo.from')}</p>
          <ul>
            {CHATS.map(({ key, count, color }) => {
              const name = t(`landing.demo.chats.${key}`);
              const isPicked = picked.some((chat) => chat.key === key);
              return (
                <li key={key}>
                  <button
                    type="button"
                    className="flex w-full items-center gap-3 px-3 py-2 text-left enabled:hover:bg-base-200 enabled:cursor-pointer focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary"
                    disabled={isPicked}
                    onClick={() => setPicked([...picked, { key, ticks: 0 }])}
                  >
                    <Avatar name={name} color={color} />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium">{name}</span>
                      <span className="block truncate text-xs text-base-content/60">
                        {t('landing.demo.messages', { count })}
                      </span>
                    </span>
                    {isPicked && (
                      <svg viewBox="0 0 20 20" className="size-5 shrink-0 text-primary max-sm:hidden" aria-hidden="true">
                        <path d="M4 10.5l4 4 8-9" fill="none" stroke="currentColor" strokeWidth="2.5" />
                      </svg>
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
        </div>

        <div className="rounded-box bg-base-100 border border-base-300 overflow-hidden">
          <p className="px-4 py-3 font-semibold border-b border-base-300">{t('landing.demo.to')}</p>
          {picked.length === 0 && <p className="px-4 py-3 text-sm text-base-content/60">{t('landing.demo.empty')}</p>}
          <ul>
            {picked.map(({ key, ticks }) => {
              const { count, color } = CHATS.find((chat) => chat.key === key)!;
              const name = t(`landing.demo.chats.${key}`);
              const done = Math.min(ticks / TICKS_PER_CHAT, 1);
              return (
                <li key={key} className="relative flex items-center gap-3 px-3 py-2">
                  <Avatar name={name} color={color} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">{name}</span>
                    <span className="block truncate text-xs text-base-content/60 tabular-nums">
                      {done === 1
                        ? t('landing.demo.messages', { count })
                        : t('landing.demo.arriving', { sent: Math.floor(count * done), total: count })}
                    </span>
                  </span>
                  {done < 1 && (
                    <span className="absolute inset-x-0 bottom-0 h-0.5 bg-primary" style={{ width: `${done * 100}%` }} />
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      </div>
      <div className="mt-3 flex min-h-8 items-center justify-between gap-3 text-sm text-base-content/70">
        <p>{t('landing.demo.hint')}</p>
        {picked.length === CHATS.length && !isMoving && (
          <button type="button" className="btn btn-sm shrink-0" onClick={() => setPicked([])}>
            {t('landing.demo.again')}
          </button>
        )}
      </div>
    </div>
  );
}
