import { useMemo, useRef, useState } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { useChats } from '../../hooks/useChats';
import { chatTitle } from './chatTitle';
import type { AccountKey, ChatInfo } from '../../types/api';

const TYPE_EMOJI: Record<ChatInfo['type'], string> = {
  user: '\u{1F464}',
  group: '\u{1F465}',
  supergroup: '\u{1F465}',
  channel: '\u{1F4E2}',
};

const KINDS = {
  all: ['user', 'group', 'supergroup', 'channel'],
  private: ['user'],
  groups: ['group', 'supergroup'],
  channels: ['channel'],
} as const satisfies Record<string, readonly ChatInfo['type'][]>;
type Kind = keyof typeof KINDS;

type SortOption = 'recent' | 'name' | 'unread';

interface ChatPickerProps {
  account: AccountKey;
  selected: ChatInfo[];
  onChange: (selected: ChatInfo[]) => void;
  /** Several chats can be selected; otherwise a new choice replaces the last one. */
  multiple?: boolean;
  /** Only chats the account can write to. */
  postableOnly?: boolean;
}

function lastActivity(isoDate: string | null, t: TFunction, language: string): string {
  if (!isoDate) return '';
  const date = new Date(isoDate);
  const days = Math.floor((Date.now() - date.getTime()) / 86_400_000);
  if (days < 1) return date.toLocaleTimeString(language, { hour: '2-digit', minute: '2-digit' });
  if (days === 1) return t('chats.yesterday');
  if (days < 7) return t('chats.daysAgo', { count: days });
  return date.toLocaleDateString(language, { year: 'numeric', month: 'short', day: 'numeric' });
}

export default function ChatPicker({
  account,
  selected,
  onChange,
  multiple = false,
  postableOnly = false,
}: ChatPickerProps) {
  const { t, i18n } = useTranslation();
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState<SortOption>('recent');
  const [kind, setKind] = useState<Kind>('all');
  const { data: allChats, isLoading, error } = useChats(account);

  const chats = useMemo(() => {
    const wanted = search.trim().toLowerCase();
    const types: readonly string[] = KINDS[kind];
    const found = (allChats ?? []).filter(
      (chat) =>
        types.includes(chat.type) &&
        (chat.can_post || !postableOnly) &&
        chatTitle(chat, t).toLowerCase().includes(wanted),
    );
    if (sort === 'name') found.sort((a, b) => a.title.localeCompare(b.title, i18n.language));
    if (sort === 'unread') found.sort((a, b) => b.unread_count - a.unread_count);
    return found; // "recent" is the order they come in
  }, [allChats, search, sort, kind, postableOnly, t, i18n.language]);

  const selectedIds = useMemo(() => new Set(selected.map((chat) => chat.id)), [selected]);
  const allShownSelected = chats.length > 0 && chats.every((chat) => selectedIds.has(chat.id));

  function toggle(chat: ChatInfo) {
    if (!multiple) onChange([chat]);
    else if (selectedIds.has(chat.id)) onChange(selected.filter((other) => other.id !== chat.id));
    else onChange([...selected, chat]);
  }

  function toggleAllShown() {
    if (allShownSelected) {
      const shown = new Set(chats.map((chat) => chat.id));
      onChange(selected.filter((chat) => !shown.has(chat.id)));
    } else {
      onChange([...selected, ...chats.filter((chat) => !selectedIds.has(chat.id))]);
    }
  }

  const parentRef = useRef<HTMLDivElement>(null);
  // eslint-disable-next-line react-hooks/incompatible-library -- only relevant to React Compiler's automatic memoization, which this project does not use
  const virtualizer = useVirtualizer({
    count: chats.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => 60,
    overscan: 5,
  });

  return (
    <div className="flex flex-col h-full min-h-0">
      <div className="p-3 space-y-2 border-b border-base-300">
        <div className="flex gap-2">
          <input
            type="search"
            className="input input-sm flex-1"
            placeholder={t('chats.search')}
            aria-label={t('chats.search')}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <select
            className="select select-sm w-28"
            aria-label={t('chats.sort')}
            value={sort}
            onChange={(e) => setSort(e.target.value as SortOption)}
          >
            <option value="recent">{t('chats.sortRecent')}</option>
            <option value="name">{t('chats.sortName')}</option>
            <option value="unread">{t('chats.sortUnread')}</option>
          </select>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="join" role="group" aria-label={t('chats.kind')}>
            {(Object.keys(KINDS) as Kind[]).map((option) => (
              <button
                key={option}
                type="button"
                className={`btn btn-xs join-item ${kind === option ? 'btn-active btn-primary' : ''}`}
                aria-pressed={kind === option}
                onClick={() => setKind(option)}
              >
                {t(`chats.kinds.${option}`)}
              </button>
            ))}
          </div>
          {multiple && chats.length > 0 && (
            <button type="button" className="btn btn-ghost btn-xs" onClick={toggleAllShown}>
              {allShownSelected ? t('chats.selectNone') : t('chats.selectAll', { count: chats.length })}
            </button>
          )}
        </div>
      </div>

      {isLoading ? (
        <div className="flex-1 p-3 space-y-2" role="status" aria-label={t('chats.loading')}>
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="flex items-center gap-3 p-2">
              <div className="skeleton h-8 w-8 rounded-full shrink-0" />
              <div className="flex-1 space-y-1">
                <div className="skeleton h-4 w-3/4" />
                <div className="skeleton h-3 w-1/3" />
              </div>
            </div>
          ))}
        </div>
      ) : error ? (
        <div className="p-3">
          <div className="alert alert-error text-sm">{error.message}</div>
        </div>
      ) : chats.length === 0 ? (
        <div className="flex-1 flex items-center justify-center text-base-content/50 p-4">
          {search || kind !== 'all' ? t('chats.noMatch') : t('chats.none')}
        </div>
      ) : (
        <div ref={parentRef} className="flex-1 min-h-0 overflow-auto">
          <div className="relative w-full" style={{ height: `${virtualizer.getTotalSize()}px` }}>
            {virtualizer.getVirtualItems().map((row) => {
              const chat = chats[row.index];
              if (!chat) return null;
              const isSelected = selectedIds.has(chat.id);
              return (
                <label
                  key={chat.id}
                  data-index={row.index}
                  ref={virtualizer.measureElement}
                  className={`absolute top-0 left-0 w-full flex items-center gap-3 cursor-pointer px-3 py-2 transition-colors hover:bg-base-200 ${
                    isSelected ? 'bg-primary/10' : ''
                  }`}
                  style={{ transform: `translateY(${row.start}px)` }}
                >
                  <input
                    type={multiple ? 'checkbox' : 'radio'}
                    className={multiple ? 'checkbox checkbox-primary checkbox-sm' : 'radio radio-primary radio-sm'}
                    checked={isSelected}
                    onChange={() => toggle(chat)}
                  />
                  <span className="text-lg shrink-0" aria-hidden="true">
                    {chat.is_self ? '\u{1F516}' : TYPE_EMOJI[chat.type]}
                  </span>
                  <span className="flex-1 min-w-0">
                    <span className={`block truncate ${isSelected ? 'font-semibold' : ''}`}>{chatTitle(chat, t)}</span>
                    <span className="block text-xs text-base-content/50">
                      {lastActivity(chat.last_message_date, t, i18n.language)}
                    </span>
                  </span>
                  {chat.unread_count > 0 && (
                    <span className="badge badge-ghost badge-sm shrink-0">
                      {chat.unread_count.toLocaleString(i18n.language)}
                    </span>
                  )}
                </label>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
