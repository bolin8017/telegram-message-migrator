import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import ChatPicker from './ChatPicker';
import ChatSelectModal from './ChatSelectModal';
import ChoiceCard from './ChoiceCard';
import MessageCalendar from './MessageCalendar';
import TransferConfirmDialog from './TransferConfirmDialog';
import { chatTitle } from './chatTitle';
import { createBatch, createJob, estimateCount } from '../../api/transfer';
import { listMessages } from '../../api/chats';
import { useMessageCounts } from '../../hooks/useMessageCounts';
import { useAuthStore } from '../../stores/authStore';
import { useTransferStore } from '../../stores/transferStore';
import { ApiError } from '../../api/client';
import { describeTransferDuration } from '../../utils/duration';
import { endOfLocalDay, formatLocalDay, startOfLocalDay } from '../../utils/localDay';
import type { AccountKey, ChatInfo, TargetType, TransferMode, TransferSettings } from '../../types/api';

/** The server takes at most this many chats in one batch. */
const MAX_CHATS = 1000;
/** Titles written out in the confirmation. */
const TITLES_SHOWN = 3;

interface DateRange {
  from: Date | undefined;
  to: Date | undefined;
}
const ANY_DATE: DateRange = { from: undefined, to: undefined };

/** "2026-12-05", the value of a date input, for a day in local time. */
function toDateInput(day: Date | undefined): string {
  if (!day) return '';
  const two = (n: number) => String(n).padStart(2, '0');
  return `${day.getFullYear()}-${two(day.getMonth() + 1)}-${two(day.getDate())}`;
}

function fromDateInput(value: string): Date | undefined {
  return value ? new Date(`${value}T00:00:00`) : undefined;
}

export default function TransferBuilder() {
  const { t, i18n } = useTranslation();

  const [sourceAccount, setSourceAccount] = useState<AccountKey>('account_a');
  const targetAccount: AccountKey = sourceAccount === 'account_a' ? 'account_b' : 'account_a';
  const accounts = {
    account_a: useAuthStore((s) => s.accountA),
    account_b: useAuthStore((s) => s.accountB),
  };
  const accountName = (key: AccountKey) =>
    accounts[key]?.name || accounts[key]?.phone || t(key === 'account_a' ? 'common.accountA' : 'common.accountB');

  const [chats, setChats] = useState<ChatInfo[]>([]);
  const [mode, setMode] = useState<TransferMode>('forward');
  const [showOrigin, setShowOrigin] = useState(false);
  const [targetType, setTargetType] = useState<TargetType>('new_chat');
  const [targetChat, setTargetChat] = useState<ChatInfo | null>(null);
  const [dateRange, setDateRange] = useState<DateRange>(ANY_DATE);
  const [calendarMonth, setCalendarMonth] = useState(new Date());
  const [includeText, setIncludeText] = useState(true);
  const [includeMedia, setIncludeMedia] = useState(true);
  const [maxFileSizeMb, setMaxFileSizeMb] = useState('');
  const [keywordWhitelist, setKeywordWhitelist] = useState('');
  const [keywordBlacklist, setKeywordBlacklist] = useState('');

  const [previewOpen, setPreviewOpen] = useState(false);
  const [targetPickerOpen, setTargetPickerOpen] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);

  const showJob = useTransferStore((s) => s.showJob);
  const showBatch = useTransferStore((s) => s.showBatch);

  const onlyChat = chats.length === 1 ? chats[0]! : null;

  function selectChats(selected: ChatInfo[]) {
    setChats(selected);
    // The calendar shows the days of one chat; another chat starts without a range.
    if (selected.length === 1 && selected[0]!.id !== onlyChat?.id) {
      setDateRange(ANY_DATE);
      setCalendarMonth(new Date());
    }
  }

  function swapAccounts() {
    setSourceAccount(targetAccount);
    setChats([]);
    setTargetChat(null);
    setDateRange(ANY_DATE);
  }

  // ── How many messages, and how long they take ────
  // The picked days are days in the user's time zone; send the instants at
  // which they start and end there.
  const dateFrom = dateRange.from ? startOfLocalDay(dateRange.from) : undefined;
  const dateTo = dateRange.to ? endOfLocalDay(dateRange.to) : undefined;
  const hasDates = dateFrom !== undefined || dateTo !== undefined;

  const { counts, counted, pace } = useMessageCounts(sourceAccount, chats);
  // For one chat the server can count within the range; for many that would
  // mean reading each of them.
  const { data: inRange, isFetching: countingRange } = useQuery({
    queryKey: ['transferEstimate', onlyChat?.id, sourceAccount, dateFrom, dateTo],
    queryFn: () => estimateCount(onlyChat!.id, sourceAccount, dateFrom, dateTo),
    enabled: onlyChat !== null && hasDates,
  });

  const jobLimit = pace?.max_messages ?? Infinity;
  const estimate = (() => {
    if (onlyChat && hasDates) return { total: inRange?.count ?? 0, isLowerBound: inRange?.capped ?? false };
    const total = counts.reduce<number>((sum, count) => sum + Math.min(count ?? 0, onlyChat ? Infinity : jobLimit), 0);
    return { total, isLowerBound: counts.includes(null) };
  })();
  const isCounting = counted < chats.length || (onlyChat !== null && hasDates && countingRange);
  const overLimit = onlyChat ? 0 : counts.filter((count) => (count ?? 0) > jobLimit).length;
  const hasFilters = !includeText || !includeMedia || !!maxFileSizeMb || !!keywordWhitelist || !!keywordBlacklist;

  const estimateLines: string[] = [];
  if (!isCounting && estimate.total > 0) {
    estimateLines.push(
      t(estimate.isLowerBound ? 'builder.estimateMore' : 'builder.estimate', { count: estimate.total }),
    );
    if (pace) {
      // A job's own limit applies per chat; the sum above already respects it.
      const effectivePace = onlyChat ? pace : { ...pace, max_messages: null };
      estimateLines.push(describeTransferDuration(estimate.total, mode, effectivePace, estimate.isLowerBound));
    }
    if (hasFilters || (hasDates && !onlyChat)) estimateLines.push(t('builder.beforeFilters'));
    if (overLimit > 0) {
      estimateLines.push(
        t('builder.overJobLimit', { count: overLimit, limit: jobLimit.toLocaleString(i18n.language) }),
      );
    }
  }

  // ── Latest messages of the one selected chat ─────
  const { data: previewData, isLoading: previewLoading } = useQuery({
    queryKey: ['previewMessages', sourceAccount, onlyChat?.id],
    queryFn: () => listMessages(sourceAccount, onlyChat!.id, { limit: 5 }),
    enabled: onlyChat !== null && previewOpen,
    staleTime: 2 * 60 * 1000,
  });
  const previewMessages = previewData?.messages ?? [];

  // ── Start ────────────────────────────────────────
  const settings: TransferSettings = {
    source_account: sourceAccount,
    mode,
    target_type: targetType,
    ...(targetType === 'manual' && targetChat ? { target_chat_id: targetChat.id } : {}),
    ...(dateFrom ? { date_from: dateFrom } : {}),
    ...(dateTo ? { date_to: dateTo } : {}),
    include_text: includeText,
    include_media: includeMedia,
    ...(maxFileSizeMb ? { max_file_size_mb: Number(maxFileSizeMb) } : {}),
    keyword_whitelist: keywordWhitelist,
    keyword_blacklist: keywordBlacklist,
    ...(mode === 'copy' && showOrigin
      ? { show_origin: true, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone }
      : {}),
  };

  const start = useMutation({
    mutationFn: async () => {
      if (onlyChat) {
        // For one's own Saved Messages the matching chat is the other account's.
        const target = onlyChat.is_self && targetType === 'new_chat' ? 'saved_messages' : targetType;
        const { job_id } = await createJob({ ...settings, target_type: target, source_chat_id: onlyChat.id });
        return () => showJob(job_id);
      }
      const { batch_id } = await createBatch({ ...settings, source_chat_ids: chats.map((chat) => chat.id) });
      return () => showBatch(batch_id);
    },
    onSuccess: (show) => show(),
  });
  const startError =
    start.error && (start.error instanceof ApiError ? start.error.detail : t('common.unexpectedError'));

  const problem =
    chats.length === 0
      ? t('builder.needChat')
      : chats.length > MAX_CHATS
        ? t('builder.tooMany', { count: MAX_CHATS })
        : targetType === 'manual' && !targetChat
          ? t('builder.needTarget')
          : !includeText && !includeMedia
            ? t('builder.needContent')
            : null;

  // ── What the confirmation says ───────────────────
  const targetLabel =
    targetType === 'new_chat'
      ? t('builder.newChat')
      : targetType === 'saved_messages'
        ? t('chats.savedMessages')
        : targetChat
          ? chatTitle(targetChat, t)
          : '';
  const titles = chats.slice(0, TITLES_SHOWN).map((chat) => chatTitle(chat, t)).join(i18n.language === 'zh-TW' ? '、' : ', ');
  const sourceLabel =
    chats.length > TITLES_SHOWN
      ? t('confirm.andMore', { titles, count: chats.length - TITLES_SHOWN })
      : titles;
  const content = [
    includeText && t('builder.includeText'),
    includeMedia && t('builder.includeMedia'),
    maxFileSizeMb && t('confirm.maxSize', { size: maxFileSizeMb }),
  ].filter((part): part is string => !!part);
  const summary = [
    { label: t('confirm.from'), value: t('confirm.inAccount', { chats: sourceLabel, account: accountName(sourceAccount) }) },
    { label: t('confirm.to'), value: t('confirm.inAccount', { chats: targetLabel, account: accountName(targetAccount) }) },
    { label: t('confirm.mode'), value: t(mode === 'forward' ? 'builder.forward' : showOrigin ? 'confirm.copyWithOrigin' : 'builder.copy') },
    ...(hasDates
      ? [
          {
            label: t('confirm.dates'),
            value: t('confirm.dateRange', {
              from: dateFrom ? formatLocalDay(dateFrom) : t('confirm.start'),
              to: dateTo ? formatLocalDay(dateTo) : t('confirm.now'),
            }),
          },
        ]
      : []),
    { label: t('confirm.content'), value: content.join(' · ') },
    ...(keywordWhitelist ? [{ label: t('confirm.whitelist'), value: keywordWhitelist }] : []),
    ...(keywordBlacklist ? [{ label: t('confirm.blacklist'), value: keywordBlacklist }] : []),
  ];
  const startLabel =
    chats.length > 1 ? t('builder.startMany', { count: chats.length }) : t('builder.start');

  return (
    <div className="space-y-4">
      {/* ── Which way ─────────────────────────────── */}
      <div className="flex items-center gap-3 rounded-box bg-base-100 border border-base-300 px-4 py-3">
        <div className="min-w-0 flex-1">
          <p className="text-xs text-base-content/60">{t('builder.from')}</p>
          <p className="font-semibold truncate">{accountName(sourceAccount)}</p>
        </div>
        <button
          type="button"
          className="btn btn-ghost btn-sm btn-circle"
          aria-label={t('builder.swap')}
          title={t('builder.swap')}
          onClick={swapAccounts}
        >
          ⇄
        </button>
        <div className="min-w-0 flex-1 text-right">
          <p className="text-xs text-base-content/60">{t('builder.to')}</p>
          <p className="font-semibold truncate">{accountName(targetAccount)}</p>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-2 items-start">
        {/* ── 1. Chats ────────────────────────────── */}
        <section className="card bg-base-100 border border-base-300 overflow-hidden">
          <div className="flex items-center justify-between gap-2 px-4 pt-3">
            <h2 className="font-semibold">{t('builder.chooseChats')}</h2>
            {chats.length > 0 && (
              <span className="text-sm text-base-content/70">
                {t('builder.selected', { count: chats.length })}
                <button type="button" className="btn btn-ghost btn-xs ml-1" onClick={() => selectChats([])}>
                  {t('builder.clear')}
                </button>
              </span>
            )}
          </div>
          <div className="h-[26rem] lg:h-[36rem]">
            <ChatPicker key={sourceAccount} account={sourceAccount} selected={chats} onChange={selectChats} multiple />
          </div>
        </section>

        <div className="space-y-4">
          {/* ── 2. Destination ─────────────────────── */}
          <section className="card bg-base-100 border border-base-300">
            <div className="card-body p-4 gap-3">
              <h2 className="font-semibold">{t('builder.where')}</h2>
              <ChoiceCard
                name="target"
                label={t('builder.newChat')}
                description={t('builder.newChatWhy', { account: accountName(targetAccount) })}
                checked={targetType === 'new_chat'}
                onSelect={() => setTargetType('new_chat')}
              />
              <ChoiceCard
                name="target"
                label={t('builder.saved')}
                description={t('builder.savedWhy')}
                checked={targetType === 'saved_messages'}
                onSelect={() => setTargetType('saved_messages')}
              />
              <ChoiceCard
                name="target"
                label={t('builder.existing')}
                description={t('builder.existingWhy', { account: accountName(targetAccount) })}
                checked={targetType === 'manual'}
                onSelect={() => {
                  setTargetType('manual');
                  if (!targetChat) setTargetPickerOpen(true);
                }}
              >
                {targetType === 'manual' && (
                  <div className="flex items-center gap-2 mt-2 pl-8 text-sm">
                    {targetChat && <span className="truncate font-medium">{chatTitle(targetChat, t)}</span>}
                    <button type="button" className="btn btn-xs" onClick={() => setTargetPickerOpen(true)}>
                      {targetChat ? t('builder.change') : t('builder.choose')}
                    </button>
                  </div>
                )}
              </ChoiceCard>
            </div>
          </section>

          {/* ── 3. How ─────────────────────────────── */}
          <section className="card bg-base-100 border border-base-300">
            <div className="card-body p-4 gap-3">
              <h2 className="font-semibold">{t('builder.how')}</h2>
              <div className="grid gap-3 sm:grid-cols-2">
                <ChoiceCard
                  name="mode"
                  label={t('builder.forward')}
                  description={t('builder.forwardWhy')}
                  checked={mode === 'forward'}
                  onSelect={() => setMode('forward')}
                />
                <ChoiceCard
                  name="mode"
                  label={t('builder.copy')}
                  description={t('builder.copyWhy', { account: accountName(targetAccount) })}
                  checked={mode === 'copy'}
                  onSelect={() => setMode('copy')}
                />
              </div>
              {mode === 'copy' && (
                <label className="flex cursor-pointer items-start gap-3 px-3">
                  <input
                    type="checkbox"
                    className="checkbox checkbox-sm mt-0.5"
                    checked={showOrigin}
                    onChange={(e) => setShowOrigin(e.target.checked)}
                  />
                  <span className="min-w-0">
                    <span className="block text-sm font-medium">{t('builder.showOrigin')}</span>
                    <span className="block text-xs text-base-content/60">{t('builder.showOriginWhy')}</span>
                  </span>
                </label>
              )}

              <details className="collapse collapse-arrow bg-base-200">
                <summary className="collapse-title text-sm font-medium">{t('builder.options')}</summary>
                <div className="collapse-content space-y-4 text-sm">
                  <fieldset>
                    <legend className="font-medium mb-1">{t('builder.dates')}</legend>
                    {onlyChat ? (
                      <MessageCalendar
                        account={sourceAccount}
                        chatId={onlyChat.id}
                        month={calendarMonth}
                        onMonthChange={setCalendarMonth}
                        selected={dateRange}
                        onSelect={setDateRange}
                      />
                    ) : (
                      <div className="flex flex-wrap items-center gap-3">
                        {(['from', 'to'] as const).map((edge) => (
                          <label key={edge} className="flex items-center gap-2">
                            {t(edge === 'from' ? 'builder.dateFrom' : 'builder.dateTo')}
                            <input
                              type="date"
                              className="input input-sm w-40"
                              value={toDateInput(dateRange[edge])}
                              onChange={(e) => setDateRange({ ...dateRange, [edge]: fromDateInput(e.target.value) })}
                            />
                          </label>
                        ))}
                      </div>
                    )}
                  </fieldset>

                  <fieldset>
                    <legend className="font-medium mb-1">{t('builder.content')}</legend>
                    <div className="flex flex-wrap gap-4">
                      <label className="flex items-center gap-2 cursor-pointer">
                        <input
                          type="checkbox"
                          className="checkbox checkbox-sm"
                          checked={includeText}
                          onChange={(e) => setIncludeText(e.target.checked)}
                        />
                        {t('builder.includeText')}
                      </label>
                      <label className="flex items-center gap-2 cursor-pointer">
                        <input
                          type="checkbox"
                          className="checkbox checkbox-sm"
                          checked={includeMedia}
                          onChange={(e) => setIncludeMedia(e.target.checked)}
                        />
                        {t('builder.includeMedia')}
                      </label>
                    </div>
                  </fieldset>

                  <label className="flex flex-col gap-1.5">
                    <span className="font-medium">{t('builder.maxSize')}</span>
                    <span className="input input-sm w-40">
                      <input
                        type="number"
                        min={1}
                        placeholder={t('builder.noLimit')}
                        value={maxFileSizeMb}
                        onChange={(e) => setMaxFileSizeMb(e.target.value)}
                      />
                      <span className="text-base-content/60">MB</span>
                    </span>
                  </label>
                  <label className="flex flex-col gap-1.5">
                    <span className="font-medium">{t('builder.whitelist')}</span>
                    <input
                      type="text"
                      className="input input-sm w-full"
                      placeholder={t('builder.keywordsPlaceholder')}
                      value={keywordWhitelist}
                      onChange={(e) => setKeywordWhitelist(e.target.value)}
                    />
                  </label>
                  <label className="flex flex-col gap-1.5">
                    <span className="font-medium">{t('builder.blacklist')}</span>
                    <input
                      type="text"
                      className="input input-sm w-full"
                      placeholder={t('builder.keywordsPlaceholder')}
                      value={keywordBlacklist}
                      onChange={(e) => setKeywordBlacklist(e.target.value)}
                    />
                  </label>
                </div>
              </details>

              {onlyChat && (
                <details
                  className="collapse collapse-arrow bg-base-200"
                  open={previewOpen}
                  onToggle={(e) => setPreviewOpen(e.currentTarget.open)}
                >
                  <summary className="collapse-title text-sm font-medium">{t('builder.preview')}</summary>
                  <div className="collapse-content text-sm space-y-2">
                    {previewLoading ? (
                      <span className="loading loading-spinner loading-sm" />
                    ) : previewMessages.length === 0 ? (
                      <p className="text-base-content/50">{t('builder.noMessages')}</p>
                    ) : (
                      previewMessages.map((msg) => (
                        <div key={msg.id}>
                          <span className="font-semibold">{msg.sender_name || t('builder.unknownSender')}</span>
                          <span className="text-xs text-base-content/50 ml-2">
                            {new Date(msg.date).toLocaleString(i18n.language, {
                              month: 'short',
                              day: 'numeric',
                              hour: '2-digit',
                              minute: '2-digit',
                            })}
                          </span>
                          {msg.text && <p className="line-clamp-1 text-base-content/70">{msg.text}</p>}
                        </div>
                      ))
                    )}
                  </div>
                </details>
              )}
            </div>
          </section>

          {/* ── Estimate and start ─────────────────── */}
          <section className="card bg-base-100 border border-base-300">
            <div className="card-body p-4 gap-3">
              <div className="text-sm space-y-1" aria-live="polite">
                {chats.length > 0 && isCounting && (
                  <p className="flex items-center gap-2 text-base-content/60">
                    <span className="loading loading-spinner loading-xs" />
                    {t('builder.counting', { done: counted, count: chats.length })}
                  </p>
                )}
                {estimateLines.map((line, i) => (
                  <p key={line} className={i === 0 ? 'font-semibold' : 'text-base-content/70'}>
                    {line}
                  </p>
                ))}
                {problem && <p className="text-base-content/60">{problem}</p>}
              </div>
              <button
                type="button"
                className="btn btn-primary btn-block"
                disabled={problem !== null}
                onClick={() => {
                  start.reset();
                  setConfirmOpen(true);
                }}
              >
                {startLabel}
              </button>
            </div>
          </section>
        </div>
      </div>

      <ChatSelectModal
        open={targetPickerOpen}
        onClose={() => setTargetPickerOpen(false)}
        onSelect={setTargetChat}
        account={targetAccount}
        selected={targetChat}
      />
      <TransferConfirmDialog
        open={confirmOpen}
        onClose={() => setConfirmOpen(false)}
        onConfirm={() => start.mutate()}
        lines={summary}
        estimate={estimateLines}
        startLabel={startLabel}
        isPending={start.isPending}
        error={startError}
      />
    </div>
  );
}
