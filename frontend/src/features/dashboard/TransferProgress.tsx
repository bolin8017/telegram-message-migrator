import { useCallback, useEffect, useRef, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  pauseJob,
  resumeJob,
  cancelJob,
  getTransferStatus,
} from '../../api/transfer';
import { useTransferStore, type BackendProgress, type TransferIssue } from '../../stores/transferStore';
import { useSSE } from '../../hooks/useSSE';
import { markJobDismissed } from './dismissedJob';
import { serverText } from '../../i18n/serverText';
import { formatLocalTime } from '../../utils/duration';
import FloodWaitTimer from '../../components/FloodWaitTimer';
import type { TransferStatus as TransferStatusType } from '../../types/api';

const TERMINAL_EVENTS = ['job_completed', 'job_failed', 'job_cancelled'] as const;

/** What the engine can be doing with each message; it can differ from what was asked for. */
const MODES = ['forward', 'relay_forward', 'copy'] as const;

function IssueList({ issues, count }: { issues: TransferIssue[]; count: number }) {
  const { t } = useTranslation();
  if (count === 0) return null;
  return (
    <details className="collapse collapse-arrow bg-base-200">
      <summary className="collapse-title text-sm font-medium">
        {t('progress.issues', { count })}
      </summary>
      <div className="collapse-content text-sm">
        {count > issues.length && (
          <p className="text-base-content/60 mb-1">{t('progress.issuesShown', { count: issues.length })}</p>
        )}
        <ul className="space-y-0.5 max-h-48 overflow-y-auto">
          {issues.map((issue) => (
            <li key={`${issue.messageId}-${issue.kind}`}>
              {t(issue.kind === 'skipped' ? 'progress.issueSkipped' : 'progress.issueFailed', {
                id: issue.messageId,
                reason: serverText(issue.reason),
              })}
            </li>
          ))}
        </ul>
      </div>
    </details>
  );
}

function formatTime(totalSeconds: number): string {
  const mins = Math.floor(totalSeconds / 60);
  const secs = Math.floor(totalSeconds % 60);
  return `${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
}

interface TransferProgressProps {
  /** The user is done with a finished job's result. */
  onDismiss?: () => void;
  /** Title of the chat when it is one of several. The queue around this then shows the results. */
  queuedTitle?: string;
}

export default function TransferProgress({ onDismiss, queuedTitle }: TransferProgressProps) {
  const { t, i18n } = useTranslation();
  const jobId = useTransferStore((s) => s.jobId);
  const status = useTransferStore((s) => s.status);
  const totalMessages = useTransferStore((s) => s.totalMessages);
  const transferredCount = useTransferStore((s) => s.transferredCount);
  const failedCount = useTransferStore((s) => s.failedCount);
  const skippedCount = useTransferStore((s) => s.skippedCount);
  const percent = useTransferStore((s) => s.percent);
  const elapsedSeconds = useTransferStore((s) => s.elapsedSeconds);
  const estimatedRemainingSeconds = useTransferStore(
    (s) => s.estimatedRemainingSeconds,
  );
  const lastError = useTransferStore((s) => s.lastError);
  const isRateLimited = useTransferStore((s) => s.isRateLimited);
  const rateLimitWaitSeconds = useTransferStore(
    (s) => s.rateLimitWaitSeconds,
  );
  const isReconnecting = useTransferStore((s) => s.isReconnecting);
  const remainingCount = useTransferStore((s) => s.remainingCount);
  const remainingFrom = useTransferStore((s) => s.remainingFrom);
  const mode = useTransferStore((s) => s.mode);
  const dailyCapResumeAt = useTransferStore((s) => s.dailyCapResumeAt);
  const alreadyTransferredCount = useTransferStore((s) => s.alreadyTransferredCount);
  const fileProgress = useTransferStore((s) => s.fileProgress);
  const issues = useTransferStore((s) => s.issues);
  const issueCount = useTransferStore((s) => s.issueCount);
  const setFileProgress = useTransferStore((s) => s.setFileProgress);
  const addIssue = useTransferStore((s) => s.addIssue);
  const updateProgress = useTransferStore((s) => s.updateProgress);
  const setStatus = useTransferStore((s) => s.setStatus);
  const reset = useTransferStore((s) => s.reset);
  const inQueue = queuedTitle !== undefined;

  // ── Refs for optimized DOM writes ────────────────────
  const percentRef = useRef<HTMLProgressElement>(null);
  const countRef = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (percentRef.current) percentRef.current.value = percent;
    if (countRef.current)
      countRef.current.textContent = String(transferredCount);
  }, [percent, transferredCount]);

  // ── Cancel confirmation ──────────────────────────────
  const [showCancelModal, setShowCancelModal] = useState(false);
  const cancelModalRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    if (showCancelModal) {
      cancelModalRef.current?.showModal();
    } else {
      cancelModalRef.current?.close();
    }
  }, [showCancelModal]);

  // ── SSE connection ───────────────────────────────────
  const sseUrl = jobId ? `/api/transfer/progress/${jobId}` : null;

  const handleProgress = useCallback(
    (data: unknown) => {
      updateProgress(data as BackendProgress);
    },
    [updateProgress],
  );

  const handleCompleted = useCallback(
    (data: unknown) => {
      const summary = data as {
        remaining?: number;
        remaining_from?: string | null;
        already_transferred?: number;
      } | null;
      if (summary?.remaining !== undefined) {
        updateProgress({ remaining_count: summary.remaining, remaining_from: summary.remaining_from ?? null });
      }
      if (summary?.already_transferred !== undefined) {
        updateProgress({ already_transferred_count: summary.already_transferred });
      }
      setStatus('completed');
    },
    [setStatus, updateProgress],
  );

  const handleFailed = useCallback(
    (data: unknown) => {
      setStatus('failed');
      const reason = (data as { error?: string } | null)?.error;
      if (reason) updateProgress({ last_error: reason });
    },
    [setStatus, updateProgress],
  );

  const handleCancelled = useCallback(() => {
    setStatus('cancelled');
  }, [setStatus]);

  const handleAuthExpired = useCallback(() => {
    setStatus('failed');
    updateProgress({ last_error: 'Telegram session expired. Please re-login.' });
  }, [setStatus, updateProgress]);

  const handleAutoPaused = useCallback(() => {
    setStatus('paused');
    updateProgress({ last_error: 'Auto-paused due to repeated rate limiting.' });
  }, [setStatus, updateProgress]);

  // A pause or resume made in another tab, or by the server, reaches this view too.
  const handlePaused = useCallback(() => setStatus('paused'), [setStatus]);
  const handleResumed = useCallback(() => setStatus('running'), [setStatus]);

  // The engine announces a FloodWait when it starts and reports it over again
  // in the next progress event, which only comes once the wait is over.
  const handleRateLimited = useCallback(
    (data: unknown) => {
      const wait = (data as { wait_seconds?: number } | null)?.wait_seconds;
      if (wait != null) updateProgress({ is_rate_limited: true, rate_limit_wait_seconds: wait });
    },
    [updateProgress],
  );

  // The job is not paused at the cap: it waits for the next 24-hour window by itself.
  const handleDailyCap = useCallback(
    (data: unknown) => {
      updateProgress({ daily_cap_resume_at: (data as { resume_at?: string } | null)?.resume_at ?? null });
    },
    [updateProgress],
  );

  const handleOpen = useCallback(() => {
    getTransferStatus()
      .then((s) => {
        if (s.progress)
          updateProgress(s.progress as unknown as BackendProgress);
        if (s.status) setStatus(s.status as TransferStatusType);
      })
      .catch((err) => {
        console.error('Failed to fetch initial transfer status:', err);
        updateProgress({ last_error: 'Failed to load transfer status.' });
      });
  }, [updateProgress, setStatus]);

  const handleFileProgress = useCallback(
    (data: unknown) => {
      const file = data as { message_id: number; phase: 'download' | 'upload'; percent: number; size_mb: number };
      setFileProgress({ messageId: file.message_id, phase: file.phase, percent: file.percent, sizeMb: file.size_mb });
    },
    [setFileProgress],
  );

  // The message in hand is done one way or another: its file is no longer moving.
  const handleTransferred = useCallback(() => setFileProgress(null), [setFileProgress]);

  const handleSkipped = useCallback(
    (data: unknown) => {
      const skipped = data as { message_id: number; reason?: string };
      setFileProgress(null);
      addIssue({ messageId: skipped.message_id, kind: 'skipped', reason: skipped.reason ?? 'no reason given' });
    },
    [addIssue, setFileProgress],
  );

  const handleMessageFailed = useCallback(
    (data: unknown) => {
      const failed = data as { message_id: number; error?: string };
      setFileProgress(null);
      addIssue({ messageId: failed.message_id, kind: 'failed', reason: failed.error ?? 'no reason given' });
    },
    [addIssue, setFileProgress],
  );

  const handleSSEError = useCallback(() => {
    updateProgress({ last_error: 'Connection lost. Attempting to reconnect...' });
  }, [updateProgress]);

  useSSE({
    url: sseUrl,
    events: {
      progress: handleProgress,
      job_completed: handleCompleted,
      job_failed: handleFailed,
      job_cancelled: handleCancelled,
      auth_expired: handleAuthExpired,
      auto_paused: handleAutoPaused,
      daily_cap: handleDailyCap,
      rate_limited: handleRateLimited,
      job_paused: handlePaused,
      job_resumed: handleResumed,
      file_progress: handleFileProgress,
      message_transferred: handleTransferred,
      message_skipped: handleSkipped,
      message_failed: handleMessageFailed,
    },
    onOpen: handleOpen,
    onError: handleSSEError,
    closeOn: TERMINAL_EVENTS,
  });

  // ── Pause / Resume / Cancel mutations ────────────────
  const pauseMutation = useMutation({
    mutationFn: pauseJob,
    onSuccess: () => setStatus('paused'),
  });

  const resumeMutation = useMutation({
    mutationFn: resumeJob,
    onSuccess: () => setStatus('running'),
  });

  const cancelMutation = useMutation({
    mutationFn: cancelJob,
    onSuccess: () => {
      setStatus('cancelled');
      setShowCancelModal(false);
    },
  });

  const number = (value: number) => value.toLocaleString(i18n.language);
  const currentMode = MODES.find((known) => known === mode);

  // ── Derived state ────────────────────────────────────
  const isTerminal =
    status === 'completed' || status === 'failed' || status === 'cancelled';
  const isRunning = status === 'running';
  const isPaused = status === 'paused';
  // A second run of the same transfer skips what the first one sent.
  const alreadyTransferredNote =
    alreadyTransferredCount > 0
      ? t('progress.already', { count: alreadyTransferredCount })
      : '';
  const nothingLeftToSend =
    alreadyTransferredCount > 0 && transferredCount === 0 && failedCount === 0 && skippedCount === alreadyTransferredCount;
  // Running, but nothing counted yet: the plan is still being built.
  const isPlanning = isRunning && totalMessages === 0 && transferredCount === 0 && skippedCount === 0;

  const handleFloodWaitExpire = useCallback(() => {
    updateProgress({ is_rate_limited: false, rate_limit_wait_seconds: null });
  }, [updateProgress]);

  return (
    <div className="card bg-base-100 border border-base-300">
      <div className="card-body">
        <h2 className="card-title text-lg">{inQueue ? queuedTitle : t('progress.title')}</h2>

        {inQueue && isTerminal && (
          <div className="flex items-center gap-2 text-sm text-base-content/80">
            <span className="loading loading-spinner loading-sm" />
            {t('queue.nextChat')}
          </div>
        )}

        {/* ── Terminal states ────────────────────────── */}
        {!inQueue && status === 'completed' && (
          <div className="alert alert-success">
            {nothingLeftToSend ? (
              <div>
                <p className="font-medium">{t('progress.nothingLeft')}</p>
                <p className="text-sm">
                  {t('progress.allDone', { count: alreadyTransferredCount })}
                </p>
              </div>
            ) : (
              <div>
                <p className="font-medium">{t('progress.completed')}</p>
                <p className="text-sm">
                  {t('progress.summary', {
                    transferred: number(transferredCount),
                    failed: number(failedCount),
                    skipped: number(skippedCount),
                    time: formatTime(elapsedSeconds),
                  })}
                </p>
                {alreadyTransferredNote && <p className="text-sm">{alreadyTransferredNote}</p>}
              </div>
            )}
          </div>
        )}

        {!inQueue && status === 'completed' && remainingCount > 0 && (
          <div className="alert alert-warning" role="alert">
            <div>
              <p className="font-medium">
                {t('progress.leftOver', { count: remainingCount })}
              </p>
              <p className="text-sm">
                {remainingFrom
                  ? t('progress.leftOverWhyFrom', { date: remainingFrom })
                  : t('progress.leftOverWhy')}
              </p>
            </div>
          </div>
        )}

        {!inQueue && status === 'failed' && (
          <div className="alert alert-error">
            <div>
              <p className="font-medium">{t('progress.failed')}</p>
              {lastError && <p className="text-sm">{serverText(lastError)}</p>}
              {lastError && /session expired|re-login required/.test(lastError) && (
                <p className="text-sm font-medium">
                  {t('progress.relogin')}
                </p>
              )}
              <p className="text-sm">
                {t('progress.beforeFailure', { count: transferredCount })}
              </p>
            </div>
          </div>
        )}

        {!inQueue && status === 'cancelled' && (
          <div className="alert alert-warning">
            <div>
              <p className="font-medium">{t('progress.cancelled')}</p>
              <p className="text-sm">
                {t('progress.beforeCancel', { count: transferredCount })}
              </p>
            </div>
          </div>
        )}

        {!inQueue && isTerminal && <IssueList issues={issues} count={issueCount} />}

        {!inQueue && isTerminal && (
          <div className="card-actions justify-end mt-2">
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => {
                markJobDismissed(jobId);
                reset();
                onDismiss?.();
              }}
            >
              {t('progress.newTransfer')}
            </button>
          </div>
        )}

        {/* ── Active progress ───────────────────────── */}
        {!isTerminal && (
          <>
            {isPlanning ? (
              /* The job reads the whole range once before it sends anything. */
              <div className="flex items-center gap-2 text-sm text-base-content/80">
                <span className="loading loading-spinner loading-sm" />
                {t('progress.planning')}
              </div>
            ) : (
              <>
                {/* Progress bar */}
                <progress
                  ref={percentRef}
                  className="progress progress-primary w-full"
                  value={percent}
                  max={100}
                />

                {/* Stats row */}
                <div className="text-sm text-base-content/80">
                  <span ref={countRef}>{transferredCount}</span>
                  {t('progress.counts', {
                    total: number(totalMessages),
                    failed: number(failedCount),
                    skipped: number(skippedCount),
                  })}
                </div>

                {/* Time info */}
                <div className="text-sm text-base-content/60 flex gap-4">
                  <span>{t('progress.elapsed', { time: formatTime(elapsedSeconds) })}</span>
                  <span>
                    {t('progress.eta', {
                      time:
                        estimatedRemainingSeconds != null
                          ? formatTime(estimatedRemainingSeconds)
                          : t('progress.calculating'),
                    })}
                  </span>
                </div>
              </>
            )}

            {alreadyTransferredNote && (
              <div className="text-sm text-base-content/60">{alreadyTransferredNote}</div>
            )}

            {/* How messages are being transferred (can differ from what was asked for) */}
            {currentMode && (
              <div className="text-sm text-base-content/60">{t(`progress.modes.${currentMode}`)}</div>
            )}

            {/* File in transit (copy mode) */}
            {fileProgress && (
              <div className="text-sm text-base-content/80">
                {t(fileProgress.phase === 'upload' ? 'progress.uploading' : 'progress.downloading', {
                  percent: fileProgress.percent,
                  size: fileProgress.sizeMb,
                })}
              </div>
            )}

            <IssueList issues={issues} count={issueCount} />

            {/* FloodWait indicator */}
            {isRateLimited && rateLimitWaitSeconds != null && (
              <FloodWaitTimer
                seconds={rateLimitWaitSeconds}
                onExpire={handleFloodWaitExpire}
              />
            )}

            {isReconnecting && (
              <div className="alert alert-warning text-sm" role="status">
                {t('progress.reconnecting')}
              </div>
            )}

            {/* Waiting at the daily cap */}
            {dailyCapResumeAt && (
              <div className="alert alert-info text-sm" role="status">
                {t('progress.dailyCap', { time: formatLocalTime(dailyCapResumeAt) })}
              </div>
            )}

            {/* Last error (non-terminal) */}
            {lastError && (
              <div className="alert alert-error text-sm">{serverText(lastError)}</div>
            )}

            {/* Controls */}
            <div className="card-actions justify-end mt-2 gap-2">
              {isRunning && (
                <button
                  type="button"
                  className="btn btn-warning btn-sm"
                  onClick={() => pauseMutation.mutate()}
                  disabled={pauseMutation.isPending}
                >
                  {pauseMutation.isPending && (
                    <span className="loading loading-spinner loading-xs" />
                  )}
                  {t('progress.pause')}
                </button>
              )}

              {isPaused && (
                <button
                  type="button"
                  className="btn btn-success btn-sm"
                  onClick={() => resumeMutation.mutate()}
                  disabled={resumeMutation.isPending}
                >
                  {resumeMutation.isPending && (
                    <span className="loading loading-spinner loading-xs" />
                  )}
                  {t('progress.resume')}
                </button>
              )}

              <button
                type="button"
                className="btn btn-error btn-sm"
                onClick={() => setShowCancelModal(true)}
                disabled={cancelMutation.isPending}
              >
                {t(inQueue ? 'queue.skip' : 'progress.cancel')}
              </button>
            </div>
          </>
        )}
      </div>

      {/* ── Cancel confirmation modal ────────────────── */}
      <dialog
        ref={cancelModalRef}
        className="modal"
        onClose={() => setShowCancelModal(false)}
      >
        <div className="modal-box">
          <h3 className="font-bold text-lg">{t(inQueue ? 'queue.skipTitle' : 'progress.cancelTitle')}</h3>
          <p className="py-4">
            {t(inQueue ? 'queue.skipText' : 'progress.cancelText', { count: transferredCount })}
          </p>
          <div className="modal-action">
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => setShowCancelModal(false)}
              disabled={cancelMutation.isPending}
            >
              {t('progress.keepRunning')}
            </button>
            <button
              type="button"
              className="btn btn-error"
              onClick={() => cancelMutation.mutate()}
              disabled={cancelMutation.isPending}
            >
              {cancelMutation.isPending && (
                <span className="loading loading-spinner loading-sm" />
              )}
              {t(inQueue ? 'queue.skip' : 'progress.cancel')}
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
