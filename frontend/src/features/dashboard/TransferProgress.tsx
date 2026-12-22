import { useCallback, useEffect, useRef, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import {
  pauseJob,
  resumeJob,
  cancelJob,
  getTransferStatus,
} from '../../api/transfer';
import { useTransferStore, type BackendProgress, type TransferIssue } from '../../stores/transferStore';
import { useSSE } from '../../hooks/useSSE';
import { markJobDismissed } from './dismissedJob';
import { formatLocalTime } from '../../utils/duration';
import FloodWaitTimer from '../../components/FloodWaitTimer';
import type { TransferStatus as TransferStatusType } from '../../types/api';

const TERMINAL_EVENTS = ['job_completed', 'job_failed', 'job_cancelled'] as const;

/** What the engine is doing with each message; it can differ from what was asked for. */
const MODE_LABELS: Record<string, string> = {
  forward: 'Forwarding (keeps the original sender)',
  relay_forward: 'Forwarding through a relay group (the destination account cannot see the source chat)',
  copy: 'Copying as new messages',
};

function IssueList({ issues, count }: { issues: TransferIssue[]; count: number }) {
  if (count === 0) return null;
  return (
    <details className="collapse collapse-arrow bg-base-200">
      <summary className="collapse-title text-sm font-medium">
        {count === 1 ? '1 message was not transferred' : `${count.toLocaleString()} messages were not transferred`}
      </summary>
      <div className="collapse-content text-sm">
        {count > issues.length && (
          <p className="text-base-content/60 mb-1">Showing the most recent {issues.length}.</p>
        )}
        <ul className="space-y-0.5 max-h-48 overflow-y-auto">
          {issues.map((issue) => (
            <li key={`${issue.messageId}-${issue.kind}`}>
              #{issue.messageId} {issue.kind}: {issue.reason}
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

export default function TransferProgress() {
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

  // ── Derived state ────────────────────────────────────
  const isTerminal =
    status === 'completed' || status === 'failed' || status === 'cancelled';
  const isRunning = status === 'running';
  const isPaused = status === 'paused';
  // A second run of the same transfer skips what the first one sent.
  const alreadyTransferredNote =
    alreadyTransferredCount > 0
      ? `${alreadyTransferredCount.toLocaleString()} ${alreadyTransferredCount === 1 ? 'message was' : 'messages were'} already transferred by an earlier job and are not sent again.`
      : '';
  const nothingLeftToSend =
    alreadyTransferredCount > 0 && transferredCount === 0 && failedCount === 0 && skippedCount === alreadyTransferredCount;
  // Running, but nothing counted yet: the plan is still being built.
  const isPlanning = isRunning && totalMessages === 0 && transferredCount === 0 && skippedCount === 0;

  const handleFloodWaitExpire = useCallback(() => {
    updateProgress({ is_rate_limited: false, rate_limit_wait_seconds: null });
  }, [updateProgress]);

  return (
    <div className="card bg-base-100 shadow-xs">
      <div className="card-body">
        <h2 className="card-title text-lg">Transfer Progress</h2>

        {/* ── Terminal states ────────────────────────── */}
        {status === 'completed' && (
          <div className="alert alert-success">
            {nothingLeftToSend ? (
              <div>
                <p className="font-medium">Nothing left to send</p>
                <p className="text-sm">
                  All {alreadyTransferredCount.toLocaleString()} messages in this range were already transferred by
                  an earlier job.
                </p>
              </div>
            ) : (
              <div>
                <p className="font-medium">Transfer completed!</p>
                <p className="text-sm">
                  {transferredCount.toLocaleString()} transferred, {failedCount}{' '}
                  failed, {skippedCount} skipped in {formatTime(elapsedSeconds)}
                </p>
                {alreadyTransferredNote && <p className="text-sm">{alreadyTransferredNote}</p>}
              </div>
            )}
          </div>
        )}

        {status === 'completed' && remainingCount > 0 && (
          <div className="alert alert-warning" role="alert">
            <div>
              <p className="font-medium">
                Not everything was transferred: {remainingCount.toLocaleString()} newer messages are left.
              </p>
              <p className="text-sm">
                This job reached the server&apos;s per-job message limit. To continue, start another
                transfer of the same chat
                {remainingFrom ? ` with the date range starting ${remainingFrom}` : ''}.
              </p>
            </div>
          </div>
        )}

        {status === 'failed' && (
          <div className="alert alert-error">
            <div>
              <p className="font-medium">Transfer failed</p>
              {lastError && <p className="text-sm">{lastError}</p>}
              {lastError?.includes('session expired') && (
                <p className="text-sm font-medium">
                  Please re-login from the account settings to continue.
                </p>
              )}
              <p className="text-sm">
                {transferredCount.toLocaleString()} transferred before failure
              </p>
            </div>
          </div>
        )}

        {status === 'cancelled' && (
          <div className="alert alert-warning">
            <div>
              <p className="font-medium">Transfer cancelled</p>
              <p className="text-sm">
                {transferredCount.toLocaleString()} transferred before
                cancellation
              </p>
            </div>
          </div>
        )}

        {isTerminal && <IssueList issues={issues} count={issueCount} />}

        {isTerminal && (
          <div className="card-actions justify-end mt-2">
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => {
                markJobDismissed(jobId);
                reset();
              }}
            >
              New Transfer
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
                Reading the source chat to plan the transfer. Long chats take a few minutes.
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
                  <span ref={countRef}>{transferredCount}</span> /{' '}
                  {totalMessages.toLocaleString()} transferred, {failedCount}{' '}
                  failed, {skippedCount} skipped
                </div>

                {/* Time info */}
                <div className="text-sm text-base-content/60 flex gap-4">
                  <span>Elapsed: {formatTime(elapsedSeconds)}</span>
                  <span>
                    ETA:{' '}
                    {estimatedRemainingSeconds != null
                      ? formatTime(estimatedRemainingSeconds)
                      : 'calculating...'}
                  </span>
                </div>
              </>
            )}

            {alreadyTransferredNote && (
              <div className="text-sm text-base-content/60">{alreadyTransferredNote}</div>
            )}

            {/* How messages are being transferred (can differ from what was asked for) */}
            {mode && MODE_LABELS[mode] && (
              <div className="text-sm text-base-content/60">{MODE_LABELS[mode]}</div>
            )}

            {/* File in transit (copy mode) */}
            {fileProgress && (
              <div className="text-sm text-base-content/80">
                {fileProgress.phase === 'upload' ? 'Uploading' : 'Downloading'} file: {fileProgress.percent}% of{' '}
                {fileProgress.sizeMb} MB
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
                The server lost its connection to Telegram. The transfer continues by itself once it is back.
              </div>
            )}

            {/* Waiting at the daily cap */}
            {dailyCapResumeAt && (
              <div className="alert alert-info text-sm" role="status">
                Daily message cap reached. The job continues by itself on {formatLocalTime(dailyCapResumeAt)}.
              </div>
            )}

            {/* Last error (non-terminal) */}
            {lastError && (
              <div className="alert alert-error text-sm">{lastError}</div>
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
                  Pause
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
                  Resume
                </button>
              )}

              <button
                type="button"
                className="btn btn-error btn-sm"
                onClick={() => setShowCancelModal(true)}
                disabled={cancelMutation.isPending}
              >
                Cancel Transfer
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
          <h3 className="font-bold text-lg">Cancel Transfer?</h3>
          <p className="py-4">
            Are you sure you want to cancel the current transfer? This action
            cannot be undone. {transferredCount.toLocaleString()} messages have
            been transferred so far.
          </p>
          <div className="modal-action">
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => setShowCancelModal(false)}
              disabled={cancelMutation.isPending}
            >
              Keep Running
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
              Cancel Transfer
            </button>
          </div>
        </div>
        <form method="dialog" className="modal-backdrop">
          <button type="submit">close</button>
        </form>
      </dialog>
    </div>
  );
}
