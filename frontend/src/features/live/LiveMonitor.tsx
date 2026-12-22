import { useEffect, useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { startLive, stopLive, getLiveStatus } from '../../api/live';
import { listChats } from '../../api/chats';
import { getTargetChats } from '../../api/transfer';
import { useLiveStore } from '../../stores/liveStore';
import { ApiError } from '../../api/client';
import type { LiveForwardStart } from '../../types/api';

type LiveMode = 'forward' | 'copy';
type LiveTargetType = 'saved_messages' | 'manual';

export default function LiveMonitor() {
  const { t, i18n } = useTranslation();
  const active = useLiveStore((s) => s.active);
  const sourceChatId = useLiveStore((s) => s.sourceChatId);
  const mode = useLiveStore((s) => s.mode);
  const stats = useLiveStore((s) => s.stats);
  const setActive = useLiveStore((s) => s.setActive);
  const setStatus = useLiveStore((s) => s.setStatus);

  // ── Form state ──────────────────────────────────────
  const [selectedSourceChatId, setSelectedSourceChatId] = useState<
    number | undefined
  >(undefined);
  const [formMode, setFormMode] = useState<LiveMode>('forward');
  const [targetType, setTargetType] = useState<LiveTargetType>('saved_messages');
  const [targetChatId, setTargetChatId] = useState<number | undefined>(
    undefined,
  );
  const [includeText, setIncludeText] = useState(true);
  const [includeMedia, setIncludeMedia] = useState(true);
  const [keywordWhitelist, setKeywordWhitelist] = useState('');
  const [keywordBlacklist, setKeywordBlacklist] = useState('');
  const [submitError, setSubmitError] = useState<string | null>(null);

  // ── Hydrate from backend on mount ─────────────────────
  useEffect(() => {
    getLiveStatus()
      .then((s) => setStatus(s))
      .catch((err) => {
        console.error('Failed to fetch live status:', err);
        setSubmitError(t('live.statusFailed'));
      });
  }, [setStatus, t]);

  // ── Source chats query (Account A) ────────────────────
  const { data: sourceChatsData, isLoading: sourceChatsLoading } = useQuery({
    queryKey: ['liveSourceChats'],
    queryFn: () => listChats('account_a', { limit: 100 }),
    enabled: !active,
  });

  const sourceChats = sourceChatsData?.chats ?? [];

  // ── Target chats query (Account B) ────────────────────
  const { data: targetChatsData, isLoading: targetChatsLoading } = useQuery({
    queryKey: ['liveTargetChats'],
    queryFn: () => getTargetChats(),
    enabled: !active && targetType === 'manual',
  });

  const targetChats = targetChatsData?.chats ?? [];

  // ── Start mutation ────────────────────────────────────
  const startMutation = useMutation({
    mutationFn: startLive,
    onSuccess: (data) => {
      setStatus({
        active: true,
        source_chat_id: data.source_chat_id,
        mode: data.mode,
        stats: {},
      });
      setSubmitError(null);
    },
    onError: (error) => {
      if (error instanceof ApiError) {
        setSubmitError(error.detail);
      } else {
        setSubmitError(t('common.unexpectedError'));
      }
    },
  });

  // ── Stop mutation ─────────────────────────────────────
  const stopMutation = useMutation({
    mutationFn: stopLive,
    onSuccess: () => {
      setActive(false);
    },
    onError: (error) => {
      if (error instanceof ApiError) {
        setSubmitError(error.detail);
      } else {
        setSubmitError(t('live.stopFailed'));
      }
    },
  });

  // ── Handlers ──────────────────────────────────────────
  function handleStart() {
    setSubmitError(null);

    if (!selectedSourceChatId) {
      setSubmitError(t('live.needSource'));
      return;
    }

    if (targetType === 'manual' && !targetChatId) {
      setSubmitError(t('live.needTarget'));
      return;
    }

    const config: LiveForwardStart = {
      source_chat_id: selectedSourceChatId,
      mode: formMode,
      target_type: targetType,
      ...(targetType === 'manual' && targetChatId
        ? { target_chat_id: targetChatId }
        : {}),
      include_text: includeText,
      include_media: includeMedia,
      keyword_whitelist: keywordWhitelist,
      keyword_blacklist: keywordBlacklist,
    };

    startMutation.mutate(config);
  }

  // ── Resolve source chat name ──────────────────────────
  const sourceChatName =
    sourceChats.find((c) => c.id === sourceChatId)?.title ??
    (sourceChatId ? t('live.chatNumber', { id: sourceChatId }) : t('live.unknown'));

  // ── Active state ──────────────────────────────────────
  if (active) {
    return (
      <div className="card bg-base-100 shadow-xs">
        <div className="card-body">
          <div className="flex items-center gap-3">
            <h2 className="card-title text-lg">{t('live.title')}</h2>
            <span className="badge badge-success animate-pulse">{t('live.badge')}</span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-sm mt-2">
            <div>
              <span className="font-medium">{t('live.activeSource')}</span> {sourceChatName}
            </div>
            <div>
              <span className="font-medium">{t('live.activeMode')}</span>{' '}
              {mode === 'forward' ? t('live.forward') : t('live.copy')}
            </div>
          </div>

          {/* Stats */}
          <div className="flex gap-4 mt-2">
            <div className="stat bg-base-200 rounded-box p-3">
              <div className="stat-title text-xs">{t('live.forwarded')}</div>
              <div className="stat-value text-lg">
                {(stats.forwarded ?? 0).toLocaleString(i18n.language)}
              </div>
            </div>
            <div className="stat bg-base-200 rounded-box p-3">
              <div className="stat-title text-xs">{t('live.errors')}</div>
              <div className="stat-value text-lg text-error">
                {(stats.failed ?? 0).toLocaleString(i18n.language)}
              </div>
            </div>
          </div>

          {submitError && (
            <div className="alert alert-error text-sm mt-2">{submitError}</div>
          )}

          <div className="card-actions justify-end mt-2">
            <button
              type="button"
              className="btn btn-error"
              onClick={() => stopMutation.mutate()}
              disabled={stopMutation.isPending}
            >
              {stopMutation.isPending && (
                <span className="loading loading-spinner loading-sm" />
              )}
              {t('live.stop')}
            </button>
          </div>
        </div>
      </div>
    );
  }

  // ── Start form (inactive state) ───────────────────────
  return (
    <div className="card bg-base-100 shadow-xs">
      <div className="card-body">
        <h2 className="card-title text-lg">{t('live.title')}</h2>
        <p className="text-sm text-base-content/70">{t('live.intro')}</p>

        {/* ── Source chat ─────────────────────────────── */}
        <div className="flex flex-col gap-1.5">
          <label className="label">
            <span className="text-sm text-base-content font-medium">{t('live.source')}</span>
          </label>
          {sourceChatsLoading ? (
            <div className="flex items-center gap-2 p-2 text-sm text-base-content/60">
              <span className="loading loading-spinner loading-xs" />
              {t('live.loadingChats')}
            </div>
          ) : (
            <select
              className="select select-sm w-full"
              value={selectedSourceChatId ?? ''}
              onChange={(e) =>
                setSelectedSourceChatId(
                  e.target.value ? Number(e.target.value) : undefined,
                )
              }
            >
              <option value="">{t('live.selectChat')}</option>
              {sourceChats.map((chat) => (
                <option key={chat.id} value={chat.id}>
                  {chat.title}
                </option>
              ))}
            </select>
          )}
        </div>

        {/* ── Mode ───────────────────────────────────── */}
        <div className="flex flex-col gap-1.5">
          <label className="label">
            <span className="text-sm text-base-content font-medium">{t('live.mode')}</span>
          </label>
          <div className="flex gap-4">
            <label className="label cursor-pointer gap-2">
              <input
                type="radio"
                name="liveMode"
                className="radio radio-primary radio-sm"
                checked={formMode === 'forward'}
                onChange={() => setFormMode('forward')}
              />
              <span className="text-sm text-base-content">{t('live.forward')}</span>
            </label>
            <label className="label cursor-pointer gap-2">
              <input
                type="radio"
                name="liveMode"
                className="radio radio-primary radio-sm"
                checked={formMode === 'copy'}
                onChange={() => setFormMode('copy')}
              />
              <span className="text-sm text-base-content">{t('live.copy')}</span>
            </label>
          </div>
        </div>

        {/* ── Target type ────────────────────────────── */}
        <div className="flex flex-col gap-1.5">
          <label className="label">
            <span className="text-sm text-base-content font-medium">{t('live.target')}</span>
          </label>
          <div className="flex gap-4">
            <label className="label cursor-pointer gap-2">
              <input
                type="radio"
                name="liveTargetType"
                className="radio radio-secondary radio-sm"
                checked={targetType === 'saved_messages'}
                onChange={() => {
                  setTargetType('saved_messages');
                  setTargetChatId(undefined);
                }}
              />
              <span className="text-sm text-base-content">{t('live.savedMessages')}</span>
            </label>
            <label className="label cursor-pointer gap-2">
              <input
                type="radio"
                name="liveTargetType"
                className="radio radio-secondary radio-sm"
                checked={targetType === 'manual'}
                onChange={() => setTargetType('manual')}
              />
              <span className="text-sm text-base-content">{t('live.specificChat')}</span>
            </label>
          </div>
        </div>

        {/* ── Target chat dropdown ────────────────────── */}
        {targetType === 'manual' && (
          <div className="flex flex-col gap-1.5">
            <label className="label">
              <span className="text-sm text-base-content">{t('live.targetChat')}</span>
            </label>
            {targetChatsLoading ? (
              <div className="flex items-center gap-2 p-2 text-sm text-base-content/60">
                <span className="loading loading-spinner loading-xs" />
                {t('live.loadingChats')}
              </div>
            ) : (
              <select
                className="select select-sm w-full"
                value={targetChatId ?? ''}
                onChange={(e) =>
                  setTargetChatId(
                    e.target.value ? Number(e.target.value) : undefined,
                  )
                }
              >
                <option value="">{t('live.selectChat')}</option>
                {targetChats.map((chat) => (
                  <option key={chat.id} value={chat.id}>
                    {chat.title}
                  </option>
                ))}
              </select>
            )}
          </div>
        )}

        {/* ── Content filters ────────────────────────── */}
        <div className="flex flex-col gap-1.5">
          <label className="label">
            <span className="text-sm text-base-content font-medium">{t('live.filters')}</span>
          </label>
          <div className="flex gap-4 flex-wrap">
            <label className="label cursor-pointer gap-2">
              <input
                type="checkbox"
                className="checkbox checkbox-sm"
                checked={includeText}
                onChange={(e) => setIncludeText(e.target.checked)}
              />
              <span className="text-sm text-base-content">{t('live.includeText')}</span>
            </label>
            <label className="label cursor-pointer gap-2">
              <input
                type="checkbox"
                className="checkbox checkbox-sm"
                checked={includeMedia}
                onChange={(e) => setIncludeMedia(e.target.checked)}
              />
              <span className="text-sm text-base-content">{t('live.includeMedia')}</span>
            </label>
          </div>
        </div>

        {/* ── Keywords ───────────────────────────────── */}
        <div className="flex flex-col gap-1.5">
          <label className="label">
            <span className="text-sm text-base-content font-medium">
              {t('live.whitelist')}
            </span>
          </label>
          <input
            type="text"
            className="input input-sm w-full"
            placeholder={t('live.keywordsPlaceholder')}
            value={keywordWhitelist}
            onChange={(e) => setKeywordWhitelist(e.target.value)}
          />
        </div>

        <div className="flex flex-col gap-1.5">
          <label className="label">
            <span className="text-sm text-base-content font-medium">
              {t('live.blacklist')}
            </span>
          </label>
          <input
            type="text"
            className="input input-sm w-full"
            placeholder={t('live.keywordsPlaceholder')}
            value={keywordBlacklist}
            onChange={(e) => setKeywordBlacklist(e.target.value)}
          />
        </div>

        {/* ── Error ──────────────────────────────────── */}
        {submitError && (
          <div className="alert alert-error text-sm mt-2">{submitError}</div>
        )}

        {/* ── Submit ─────────────────────────────────── */}
        <div className="card-actions justify-end mt-2">
          <button
            type="button"
            className="btn btn-primary"
            onClick={handleStart}
            disabled={startMutation.isPending}
          >
            {startMutation.isPending && (
              <span className="loading loading-spinner loading-sm" />
            )}
            {t('live.start')}
          </button>
        </div>
      </div>
    </div>
  );
}
