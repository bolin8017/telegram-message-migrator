import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { cancelQueue, getQueue, removeFromQueue } from '../../api/transfer';
import { serverText } from '../../i18n/serverText';
import { useTransferStore } from '../../stores/transferStore';
import { markJobDismissed } from './dismissedJob';
import TransferProgress from './TransferProgress';
import type { QueuedChat, TransferStatus } from '../../types/api';

const POLL_MS = 3000;

const BADGES: Record<TransferStatus, string> = {
  queued: 'badge-ghost',
  pending: 'badge-info',
  running: 'badge-info',
  paused: 'badge-warning',
  completed: 'badge-success',
  failed: 'badge-error',
  cancelled: 'badge-ghost',
  interrupted: 'badge-warning',
};
const ACTIVE: ReadonlySet<TransferStatus> = new Set(['pending', 'running', 'paused']);
const FINISHED: ReadonlySet<TransferStatus> = new Set(['completed', 'failed', 'cancelled']);

function ChatRow({ chat, onRemove }: { chat: QueuedChat; onRemove?: () => void }) {
  const { t, i18n } = useTranslation();
  const title = chat.title || t('chats.deletedAccount');
  const outcome: string[] = [];
  if (ACTIVE.has(chat.status) && chat.total_messages > 0) {
    outcome.push(
      t('queue.ofTotal', {
        done: (chat.transferred_count + chat.failed_count + chat.skipped_count).toLocaleString(i18n.language),
        total: chat.total_messages.toLocaleString(i18n.language),
      }),
    );
  } else if (chat.status !== 'queued') {
    if (chat.transferred_count > 0 || chat.status === 'completed') {
      outcome.push(t('queue.sent', { count: chat.transferred_count }));
    }
    if (chat.already_transferred_count > 0) outcome.push(t('queue.already', { count: chat.already_transferred_count }));
    const skipped = chat.skipped_count - chat.already_transferred_count;
    if (skipped > 0) outcome.push(t('queue.skipped', { count: skipped }));
    if (chat.failed_count > 0) outcome.push(t('queue.failed', { count: chat.failed_count }));
    if (chat.remaining_count > 0) outcome.push(t('queue.remaining', { count: chat.remaining_count }));
  }

  return (
    <li className="flex items-center gap-3 px-3 py-2">
      <div className="flex-1 min-w-0">
        <p className="truncate text-sm font-medium">{title}</p>
        {outcome.length > 0 && <p className="text-xs text-base-content/60">{outcome.join(' · ')}</p>}
        {chat.status === 'failed' && chat.error && <p className="text-xs text-error">{serverText(chat.error)}</p>}
      </div>
      <span className={`badge badge-sm shrink-0 ${BADGES[chat.status]}`}>{t(`queue.status.${chat.status}`)}</span>
      {onRemove && (
        <button
          type="button"
          className="btn btn-ghost btn-xs btn-circle"
          aria-label={t('queue.remove', { title })}
          onClick={onRemove}
        >
          ✕
        </button>
      )}
    </li>
  );
}

interface QueueProgressProps {
  batchId: string;
  /** The user is done with the result. */
  onDismiss: () => void;
}

/** Several chats transferred one after another: the one in hand, and how the others are doing. */
export default function QueueProgress({ batchId, onDismiss }: QueueProgressProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const queryKey = ['transferQueue', batchId];
  const {
    data: queue,
    error: loadError,
    refetch,
  } = useQuery({
    queryKey,
    queryFn: getQueue,
    staleTime: 0,
    refetchInterval: (query) => (query.state.data?.is_running === false ? false : POLL_MS),
  });

  const jobId = useTransferStore((s) => s.jobId);
  const jobStatus = useTransferStore((s) => s.status);
  const showJob = useTransferStore((s) => s.showJob);
  const reset = useTransferStore((s) => s.reset);

  // The progress view below follows whichever chat the server has in hand.
  const currentJobId = queue?.is_running ? queue.current_job_id : null;
  useEffect(() => {
    if (currentJobId && currentJobId !== jobId) showJob(currentJobId);
  }, [currentJobId, jobId, showJob]);

  // The end of a chat reaches this page through its own stream, before the next poll.
  useEffect(() => {
    if (jobStatus !== 'idle' && FINISHED.has(jobStatus)) void refetch();
  }, [jobStatus, refetch]);

  const remove = useMutation({
    mutationFn: removeFromQueue,
    onSettled: () => queryClient.invalidateQueries({ queryKey: ['transferQueue', batchId] }),
  });

  const [confirmingCancel, setConfirmingCancel] = useState(false);
  const cancelRef = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (confirmingCancel) cancelRef.current?.showModal();
    else cancelRef.current?.close();
  }, [confirmingCancel]);
  const cancelAll = useMutation({
    mutationFn: cancelQueue,
    onSuccess: () => {
      setConfirmingCancel(false);
      void refetch();
    },
  });

  if (!queue) {
    return (
      <div className="card bg-base-100 shadow-xs">
        <div className="card-body">
          {loadError ? (
            <div className="alert alert-error text-sm">{t('queue.loadFailed')}</div>
          ) : (
            <span className="loading loading-spinner" />
          )}
        </div>
      </div>
    );
  }

  const { chats, is_running: isRunning } = queue;
  const done = chats.filter((chat) => FINISHED.has(chat.status)).length;
  const sum = (field: 'transferred_count' | 'failed_count') => chats.reduce((total, chat) => total + chat[field], 0);
  const failed = sum('failed_count');
  const current = chats.find((chat) => chat.job_id === currentJobId);

  return (
    <div className="space-y-4">
      <div className="card bg-base-100 border border-base-300">
        <div className="card-body p-4 gap-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="card-title text-lg">
              {isRunning ? t('queue.title', { count: chats.length }) : t('queue.titleDone')}
            </h2>
            {isRunning ? (
              <button type="button" className="btn btn-error btn-outline btn-sm" onClick={() => setConfirmingCancel(true)}>
                {t('queue.cancelAll')}
              </button>
            ) : (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => {
                  markJobDismissed(batchId);
                  reset();
                  onDismiss();
                }}
              >
                {t('queue.done')}
              </button>
            )}
          </div>
          <progress className="progress progress-primary w-full" value={done} max={chats.length} />
          <p className="text-sm text-base-content/80">
            {t('queue.progress', { done, count: chats.length })} ·{' '}
            {t('queue.summary', { count: sum('transferred_count') })}
          </p>
          {!isRunning && failed > 0 && <p className="text-sm">{t('queue.notSent', { count: failed })}</p>}
          {queue.stopped_reason && (
            <div className="alert alert-warning text-sm" role="alert">
              <div>
                <p className="font-medium">{t('queue.stopped', { reason: serverText(queue.stopped_reason) })}</p>
                <p>{t('queue.stoppedHint')}</p>
              </div>
            </div>
          )}
          {isRunning && loadError && <div className="alert alert-warning text-sm">{t('queue.loadFailed')}</div>}
          {remove.error && <div className="alert alert-error text-sm">{remove.error.message}</div>}
        </div>
      </div>

      {isRunning && current && jobId === current.job_id && (
        <TransferProgress key={current.job_id} queuedTitle={current.title || t('chats.deletedAccount')} />
      )}

      <ul className="card bg-base-100 border border-base-300 divide-y divide-base-200 max-h-[32rem] overflow-y-auto">
        {chats.map((chat) => (
          <ChatRow
            key={chat.job_id}
            chat={chat}
            onRemove={isRunning && chat.status === 'queued' ? () => remove.mutate(chat.job_id) : undefined}
          />
        ))}
      </ul>

      <dialog ref={cancelRef} className="modal" onClose={() => setConfirmingCancel(false)}>
        <div className="modal-box">
          <h3 className="font-bold text-lg">{t('queue.cancelAllTitle')}</h3>
          <p className="py-4">{t('queue.cancelAllText')}</p>
          {cancelAll.error && <div className="alert alert-error text-sm">{cancelAll.error.message}</div>}
          <div className="modal-action">
            <button type="button" className="btn btn-ghost" onClick={() => setConfirmingCancel(false)}>
              {t('progress.keepRunning')}
            </button>
            <button
              type="button"
              className="btn btn-error"
              disabled={cancelAll.isPending}
              onClick={() => cancelAll.mutate()}
            >
              {t('queue.cancelAll')}
            </button>
          </div>
        </div>
        <form method="dialog" className="modal-backdrop">
          <button type="submit">{t('common.close')}</button>
        </form>
      </dialog>
    </div>
  );
}
